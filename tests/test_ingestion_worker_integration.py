import asyncio
import json
import os
from io import BytesIO
from uuid import uuid4

import pytest
import httpx2 as httpx
from sqlalchemy import select

from app.core.config import Settings
from app.core.database import Database
from app.main import create_app
from app.modules.document.models import (
    DocumentVersion,
    IngestionJob,
    IngestionJobStatus,
    IngestionStatus,
)
from app.modules.document.service import DocumentService, prepare_upload_from_bytes
from app.modules.document.storage import DownloadedObject, ObjectStat, StoredObject
from app.modules.ingestion.docx_parser import DocxParser
from app.modules.ingestion.ocr import OcrProviderError
from app.modules.ingestion.parsers import MarkdownParser, ParserRegistry
from app.modules.ingestion.queue import IngestionJobQueue
from app.modules.ingestion.pdf_parser import PdfParser
from app.modules.ingestion.worker import IngestionWorker, WorkerRunStatus
from app.modules.knowledge.models import KnowledgeBase
from app.modules.knowledge.service import (
    create_folder,
    create_knowledge_base,
    delete_knowledge_base,
)
from tests.docx_fixture import build_docx_with_image
from tests.ocr_fixture import FakeOcrProvider
from tests.pdf_fixture import build_pdf


pytestmark = pytest.mark.integration


def require_database() -> None:
    if os.getenv("RAG_RUN_DB_TESTS") != "1":
        pytest.skip("set RAG_RUN_DB_TESTS=1 to run MySQL integration tests")


class FakeObjectStorage:
    bucket = "worker-documents"

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    async def initialize(self) -> None:
        return None

    async def ping(self) -> None:
        return None

    async def put_object(
        self,
        *,
        object_key: str,
        data: BytesIO,
        length: int,
        content_type: str,
        metadata: dict[str, str] | None = None,
    ) -> StoredObject:
        self.objects[object_key] = data.read(length)
        return StoredObject(self.bucket, object_key, "etag", None)

    async def download_object(
        self,
        *,
        object_key: str,
        destination,
    ) -> DownloadedObject:
        content = self.objects[object_key]
        destination.write(content)
        destination.seek(0)
        return DownloadedObject(self.bucket, object_key, len(content))

    async def remove_object(self, *, object_key: str) -> None:
        self.objects.pop(object_key, None)

    async def stat_object(self, *, object_key: str) -> ObjectStat:
        content = self.objects[object_key]
        return ObjectStat(self.bucket, object_key, len(content), "application/json", "etag")


async def create_tree(database: Database) -> tuple[str, str]:
    marker = str(uuid4())
    async with database.session() as session:
        creation = await create_knowledge_base(
            session,
            name=f"Worker vertical slice {marker}",
        )
        child = await create_folder(
            session,
            knowledge_base_id=creation.knowledge_base.id,
            parent_id=creation.root_folder.id,
            name="Worker documents",
        )
        return creation.knowledge_base.id, child.folder.id


async def cleanup(database: Database, knowledge_base_id: str) -> None:
    async with database.session() as session:
        knowledge_base = await session.get(KnowledgeBase, knowledge_base_id)
        if knowledge_base is not None:
            await delete_knowledge_base(session, knowledge_base_id=knowledge_base_id)


def services(settings: Settings, database: Database, storage: FakeObjectStorage):
    document_service = DocumentService(
        database=database,
        storage=storage,
        max_upload_bytes=settings.document_max_upload_bytes,
    )
    queue = IngestionJobQueue(
        database=database,
        lease_seconds=settings.ingestion_worker_lease_seconds,
        retry_base_seconds=settings.ingestion_worker_retry_base_seconds,
    )
    worker = IngestionWorker(
        queue=queue,
        storage=storage,
        parsers=ParserRegistry([MarkdownParser()]),
        spool_max_bytes=1024,
    )
    return document_service, worker


def test_markdown_runs_from_upload_to_normalized_artifact_and_cleanup():
    require_database()

    async def scenario() -> None:
        settings = Settings()
        database = Database(settings)
        storage = FakeObjectStorage()
        knowledge_base_id, folder_id = await create_tree(database)
        document_service, worker = services(settings, database, storage)
        try:
            pdf = await document_service.create_document(
                knowledge_base_id=knowledge_base_id,
                folder_id=folder_id,
                upload=prepare_upload_from_bytes(
                    filename="先上传.pdf",
                    content_type="application/pdf",
                    content=b"not processed in this step",
                ),
                created_by="integration-test",
            )
            markdown = await document_service.create_document(
                knowledge_base_id=knowledge_base_id,
                folder_id=folder_id,
                upload=prepare_upload_from_bytes(
                    filename="权限说明.md",
                    content_type="text/markdown",
                    content="# 权限\n\n只返回用户有权读取的内容。".encode(),
                ),
                created_by="integration-test",
            )

            result = await worker.run_once(worker_id="markdown-worker")
            assert result.status is WorkerRunStatus.SUCCEEDED
            assert result.job_id == markdown.ingestion_job.id

            async with database.session() as session:
                markdown_version = await session.get(
                    DocumentVersion,
                    markdown.version.id,
                )
                pdf_version = await session.get(DocumentVersion, pdf.version.id)
                pdf_job = await session.get(IngestionJob, pdf.ingestion_job.id)
                assert markdown_version is not None
                assert pdf_version is not None
                assert pdf_job is not None
                assert markdown_version.ingestion_status == IngestionStatus.READY.value
                assert markdown_version.parser_tool == "parse_markdown"
                assert markdown_version.normalized_schema_version == 1
                assert markdown_version.parsed_storage_object_key is not None
                assert markdown_version.parsed_sha256 is not None
                assert markdown_version.chunk_schema_version == 1
                assert markdown_version.chunk_storage_object_key is not None
                assert markdown_version.chunk_count == 1
                assert markdown_version.pending_ocr_count == 0
                assert pdf_version.ingestion_status == IngestionStatus.PENDING.value
                assert pdf_job.status == IngestionJobStatus.PENDING.value
                artifact_key = markdown_version.parsed_storage_object_key
                chunk_key = markdown_version.chunk_storage_object_key

            artifact = json.loads(storage.objects[artifact_key])
            assert artifact["schema_version"] == 1
            assert artifact["document_id"] == markdown.document.id
            assert [block["text"] for block in artifact["blocks"]] == [
                "权限",
                "只返回用户有权读取的内容。",
            ]
            chunks = json.loads(storage.objects[chunk_key])
            assert chunks["folder_scope_id"] == folder_id
            assert chunks["chunks"][0]["text"] == "权限\n\n只返回用户有权读取的内容。"
            preview = await document_service.get_chunk_artifact(
                knowledge_base_id=knowledge_base_id,
                document_id=markdown.document.id,
            )
            assert preview.folder_scope_id == folder_id
            assert preview.chunk_count == 1

            deleted_markdown = await document_service.delete_document(
                knowledge_base_id=knowledge_base_id,
                document_id=markdown.document.id,
            )
            assert deleted_markdown.cleanup_succeeded == 1
            assert markdown.version.storage_object_key not in storage.objects
            assert artifact_key not in storage.objects
            assert chunk_key not in storage.objects

            await document_service.delete_document(
                knowledge_base_id=knowledge_base_id,
                document_id=pdf.document.id,
            )
            assert storage.objects == {}
        finally:
            await cleanup(database, knowledge_base_id)
            await database.dispose()

    asyncio.run(scenario())


def test_invalid_markdown_records_retry_without_creating_artifact():
    require_database()

    async def scenario() -> None:
        settings = Settings()
        database = Database(settings)
        storage = FakeObjectStorage()
        knowledge_base_id, folder_id = await create_tree(database)
        document_service, worker = services(settings, database, storage)
        try:
            created = await document_service.create_document(
                knowledge_base_id=knowledge_base_id,
                folder_id=folder_id,
                upload=prepare_upload_from_bytes(
                    filename="编码错误.md",
                    content_type="text/markdown",
                    content=b"\xff\xfe",
                ),
                created_by="integration-test",
            )

            result = await worker.run_once(worker_id="markdown-worker")
            assert result.status is WorkerRunStatus.RETRY_SCHEDULED
            assert "valid UTF-8" in (result.detail or "")

            async with database.session() as session:
                version = await session.get(DocumentVersion, created.version.id)
                job = await session.scalar(
                    select(IngestionJob).where(
                        IngestionJob.id == created.ingestion_job.id
                    )
                )
                assert version is not None
                assert job is not None
                assert version.ingestion_status == IngestionStatus.PENDING.value
                assert version.parsed_storage_object_key is None
                assert "valid UTF-8" in (version.error_message or "")
                assert job.status == IngestionJobStatus.FAILED.value
                assert job.attempt_count == 1
        finally:
            await document_service.delete_document(
                knowledge_base_id=knowledge_base_id,
                document_id=created.document.id,
            )
            await cleanup(database, knowledge_base_id)
            await database.dispose()

    asyncio.run(scenario())


def test_admin_api_previews_validated_current_chunk_artifact():
    require_database()

    async def scenario() -> None:
        marker = uuid4().hex
        settings = Settings(
            _env_file=None,
            app_env="test",
            admin_username="chunk-admin",
            admin_password="chunk-password",
            admin_session_secret=f"chunk-preview-session-{marker}",
        )
        database = Database(settings)
        storage = FakeObjectStorage()
        app = create_app(settings, database=database, object_storage=storage)
        knowledge_base_id, folder_id = await create_tree(database)
        service = app.state.document_service
        created = await service.create_document(
            knowledge_base_id=knowledge_base_id,
            folder_id=folder_id,
            upload=prepare_upload_from_bytes(
                filename="预览.md",
                content_type="text/markdown",
                content="# 第一节\n\n权限内容 A\n\n# 第二节\n\n权限内容 B".encode(),
            ),
            created_by="integration-test",
        )
        worker = IngestionWorker(
            queue=IngestionJobQueue(
                database=database,
                lease_seconds=settings.ingestion_worker_lease_seconds,
                retry_base_seconds=settings.ingestion_worker_retry_base_seconds,
            ),
            storage=storage,
            parsers=ParserRegistry([MarkdownParser()]),
            spool_max_bytes=1024,
        )
        try:
            result = await worker.run_once(worker_id="chunk-preview-worker")
            assert result.status is WorkerRunStatus.SUCCEEDED

            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                path = (
                    f"/api/v1/admin/knowledge-bases/{knowledge_base_id}/"
                    f"documents/{created.document.id}/chunks"
                )
                unauthenticated = await client.get(path)
                assert unauthenticated.status_code == 401
                login = await client.post(
                    "/api/v1/auth/login",
                    json={
                        "username": "chunk-admin",
                        "password": "chunk-password",
                    },
                )
                assert login.status_code == 200
                preview = await client.get(path, params={"limit": 1})
                assert preview.status_code == 200
                payload = preview.json()["data"]
                assert payload["folder_scope_id"] == folder_id
                assert payload["chunk_count"] == 2
                assert payload["truncated"] is True
                assert len(payload["chunks"]) == 1
                assert payload["chunks"][0]["text"] == "第一节\n\n权限内容 A"
        finally:
            await service.delete_document(
                knowledge_base_id=knowledge_base_id,
                document_id=created.document.id,
            )
            await cleanup(database, knowledge_base_id)
            await database.dispose()

    asyncio.run(scenario())


def test_docx_worker_stores_embedded_images_and_deletes_every_artifact():
    require_database()

    async def scenario() -> None:
        settings = Settings()
        database = Database(settings)
        storage = FakeObjectStorage()
        knowledge_base_id, folder_id = await create_tree(database)
        document_service = DocumentService(
            database=database,
            storage=storage,
            max_upload_bytes=settings.document_max_upload_bytes,
        )
        worker = IngestionWorker(
            queue=IngestionJobQueue(
                database=database,
                lease_seconds=settings.ingestion_worker_lease_seconds,
                retry_base_seconds=settings.ingestion_worker_retry_base_seconds,
            ),
            storage=storage,
            parsers=ParserRegistry([DocxParser()]),
            spool_max_bytes=1024,
        )
        try:
            created = await document_service.create_document(
                knowledge_base_id=knowledge_base_id,
                folder_id=folder_id,
                upload=prepare_upload_from_bytes(
                    filename="权限设计.docx",
                    content_type=(
                        "application/vnd.openxmlformats-officedocument."
                        "wordprocessingml.document"
                    ),
                    content=build_docx_with_image(),
                ),
                created_by="integration-test",
            )

            result = await worker.run_once(worker_id="docx-worker")
            assert result.status is WorkerRunStatus.SUCCEEDED

            async with database.session() as session:
                version = await session.get(DocumentVersion, created.version.id)
                assert version is not None
                assert version.ingestion_status == IngestionStatus.READY.value
                assert version.parser_tool == "parse_docx"
                assert version.parsed_storage_object_key is not None
                assert version.parsed_asset_manifest is not None
                assert len(version.parsed_asset_manifest) == 1
                assert version.pending_ocr_count == 0
                assert version.chunk_storage_object_key is not None
                assert version.chunk_count > 0
                normalized_key = version.parsed_storage_object_key
                image_key = version.parsed_asset_manifest[0]

            normalized = json.loads(storage.objects[normalized_key])
            image_blocks = [
                block for block in normalized["blocks"] if block["block_type"] == "image"
            ]
            assert len(image_blocks) == 1
            assert image_blocks[0]["image"]["storage_object_key"] == image_key
            assert storage.objects[image_key]

            deleted = await document_service.delete_document(
                knowledge_base_id=knowledge_base_id,
                document_id=created.document.id,
            )
            assert deleted.cleanup_succeeded == 1
            assert storage.objects == {}
        finally:
            await cleanup(database, knowledge_base_id)
            await database.dispose()

    asyncio.run(scenario())


def test_pdf_worker_stores_page_bbox_and_scan_classification():
    require_database()

    async def scenario() -> None:
        settings = Settings()
        database = Database(settings)
        storage = FakeObjectStorage()
        knowledge_base_id, folder_id = await create_tree(database)
        document_service = DocumentService(
            database=database,
            storage=storage,
            max_upload_bytes=settings.document_max_upload_bytes,
        )
        worker = IngestionWorker(
            queue=IngestionJobQueue(
                database=database,
                lease_seconds=settings.ingestion_worker_lease_seconds,
                retry_base_seconds=settings.ingestion_worker_retry_base_seconds,
            ),
            storage=storage,
            parsers=ParserRegistry([PdfParser()]),
            spool_max_bytes=1024,
            ocr_provider=FakeOcrProvider(),
        )
        try:
            created = await document_service.create_document(
                knowledge_base_id=knowledge_base_id,
                folder_id=folder_id,
                upload=prepare_upload_from_bytes(
                    filename="扫描文档.pdf",
                    content_type="application/pdf",
                    content=build_pdf(with_text=False, full_page_image=True),
                ),
                created_by="integration-test",
            )

            result = await worker.run_once(worker_id="pdf-worker")
            assert result.status is WorkerRunStatus.SUCCEEDED

            async with database.session() as session:
                version = await session.get(DocumentVersion, created.version.id)
                assert version is not None
                assert version.ingestion_status == IngestionStatus.READY.value
                assert version.parser_tool == "parse_pdf"
                assert version.parsed_storage_object_key is not None
                assert version.parsed_asset_manifest is not None
                assert len(version.parsed_asset_manifest) == 1
                assert version.pending_ocr_count == 0
                assert version.completed_ocr_count == 1
                assert version.ocr_provider == "fake-ocr"
                assert version.ocr_completed_at is not None
                normalized_key = version.parsed_storage_object_key
                chunk_key = version.chunk_storage_object_key

            normalized = json.loads(storage.objects[normalized_key])
            assert normalized["pages"][0]["ocr_required"] is True
            assert normalized["pages"][0]["max_image_coverage"] == 1.0
            assert normalized["blocks"][0]["text"] == "权限 OCR 已完成"
            assert normalized["blocks"][0]["image"]["ocr_status"] == "COMPLETED"
            assert normalized["blocks"][0]["image"]["ocr_provider"] == "fake-ocr"
            assert normalized["blocks"][0]["image"]["ocr_mean_confidence"] == 0.98
            assert normalized["blocks"][0]["image"]["ocr_spans"][0][
                "source_bbox"
            ] == [0.0, 0.0, 612.0, 792.0]
            assert normalized["blocks"][0]["source"]["page_number"] == 1
            assert normalized["blocks"][0]["source"]["bbox"] == [
                0.0,
                0.0,
                612.0,
                792.0,
            ]
            chunks = json.loads(storage.objects[chunk_key])
            assert chunks["chunks"][0]["text"] == "权限 OCR 已完成"

            deleted = await document_service.delete_document(
                knowledge_base_id=knowledge_base_id,
                document_id=created.document.id,
            )
            assert deleted.cleanup_succeeded == 1
            assert storage.objects == {}
        finally:
            await cleanup(database, knowledge_base_id)
            await database.dispose()

    asyncio.run(scenario())


def test_ocr_failure_retries_without_publishing_partial_artifact():
    require_database()

    class FailingOcrProvider:
        name = "failing-ocr"

        def recognize(self, *, content: bytes, content_type: str):
            raise OcrProviderError("synthetic OCR outage")

    async def scenario() -> None:
        settings = Settings()
        database = Database(settings)
        storage = FakeObjectStorage()
        knowledge_base_id, folder_id = await create_tree(database)
        document_service = DocumentService(
            database=database,
            storage=storage,
            max_upload_bytes=settings.document_max_upload_bytes,
        )
        worker = IngestionWorker(
            queue=IngestionJobQueue(
                database=database,
                lease_seconds=settings.ingestion_worker_lease_seconds,
                retry_base_seconds=settings.ingestion_worker_retry_base_seconds,
            ),
            storage=storage,
            parsers=ParserRegistry([PdfParser()]),
            spool_max_bytes=1024,
            ocr_provider=FailingOcrProvider(),
        )
        try:
            created = await document_service.create_document(
                knowledge_base_id=knowledge_base_id,
                folder_id=folder_id,
                upload=prepare_upload_from_bytes(
                    filename="OCR失败.pdf",
                    content_type="application/pdf",
                    content=build_pdf(with_text=False, full_page_image=True),
                ),
                created_by="integration-test",
            )

            result = await worker.run_once(worker_id="failing-ocr-worker")
            assert result.status is WorkerRunStatus.RETRY_SCHEDULED
            assert result.detail == "synthetic OCR outage"

            async with database.session() as session:
                version = await session.get(DocumentVersion, created.version.id)
                job = await session.get(IngestionJob, created.ingestion_job.id)
                assert version is not None
                assert job is not None
                assert version.ingestion_status == IngestionStatus.PENDING.value
                assert version.pending_ocr_count == 0
                assert version.completed_ocr_count == 0
                assert version.parsed_storage_object_key is None
                assert version.parsed_asset_manifest is None
                assert version.error_message == "synthetic OCR outage"
                assert job.status == IngestionJobStatus.FAILED.value
            assert set(storage.objects) == {created.version.storage_object_key}
        finally:
            await document_service.delete_document(
                knowledge_base_id=knowledge_base_id,
                document_id=created.document.id,
            )
            await cleanup(database, knowledge_base_id)
            await database.dispose()

    asyncio.run(scenario())
