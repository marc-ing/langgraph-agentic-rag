import asyncio
import json
import os
from io import BytesIO
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.core.database import Database
from app.modules.document.models import DocumentVersion, IngestionStatus
from app.modules.document.service import DocumentService, prepare_upload_from_bytes
from app.modules.document.storage import (
    MinioObjectStorage,
    ObjectStorageUnavailableError,
)
from app.modules.ingestion.docx_parser import DocxParser
from app.modules.ingestion.parsers import ParserRegistry
from app.modules.ingestion.pdf_parser import PdfParser
from app.modules.ingestion.queue import IngestionJobQueue
from app.modules.ingestion.worker import IngestionWorker, WorkerRunStatus
from app.modules.knowledge.models import KnowledgeBase
from app.modules.knowledge.service import (
    create_folder,
    create_knowledge_base,
    delete_knowledge_base,
)
from tests.docx_fixture import ONE_PIXEL_PNG, build_docx_with_image
from tests.ocr_fixture import FakeOcrProvider
from tests.pdf_fixture import build_pdf


pytestmark = [pytest.mark.integration, pytest.mark.minio_integration]


def require_services() -> None:
    if os.getenv("RAG_RUN_DB_TESTS") != "1":
        pytest.skip("set RAG_RUN_DB_TESTS=1 to run the MySQL integration test")
    if os.getenv("RAG_RUN_MINIO_TESTS") != "1":
        pytest.skip("set RAG_RUN_MINIO_TESTS=1 to run the MinIO integration test")


def test_real_minio_docx_image_pipeline_and_cleanup():
    require_services()

    async def scenario() -> None:
        settings = Settings()
        database = Database(settings)
        storage = MinioObjectStorage(settings)
        knowledge_base_id = ""
        document_id = ""
        keys: list[str] = []
        await storage.initialize()
        try:
            marker = str(uuid4())
            async with database.session() as session:
                creation = await create_knowledge_base(
                    session,
                    name=f"Real DOCX worker {marker}",
                )
                child = await create_folder(
                    session,
                    knowledge_base_id=creation.knowledge_base.id,
                    parent_id=creation.root_folder.id,
                    name="DOCX images",
                )
                knowledge_base_id = creation.knowledge_base.id
                folder_id = child.folder.id

            service = DocumentService(
                database=database,
                storage=storage,
                max_upload_bytes=settings.document_max_upload_bytes,
            )
            created = await service.create_document(
                knowledge_base_id=knowledge_base_id,
                folder_id=folder_id,
                upload=prepare_upload_from_bytes(
                    filename="真实图片链路.docx",
                    content_type=(
                        "application/vnd.openxmlformats-officedocument."
                        "wordprocessingml.document"
                    ),
                    content=build_docx_with_image(),
                ),
                created_by="integration-test",
            )
            document_id = created.document.id
            keys.append(created.version.storage_object_key)

            worker = IngestionWorker(
                queue=IngestionJobQueue(
                    database=database,
                    lease_seconds=settings.ingestion_worker_lease_seconds,
                    retry_base_seconds=settings.ingestion_worker_retry_base_seconds,
                ),
                storage=storage,
                parsers=ParserRegistry([DocxParser()]),
                spool_max_bytes=settings.ingestion_worker_spool_max_bytes,
            )
            result = await worker.run_once(worker_id="real-minio-docx-worker")
            assert result.status is WorkerRunStatus.SUCCEEDED

            async with database.session() as session:
                version = await session.get(DocumentVersion, created.version.id)
                assert version is not None
                assert version.ingestion_status == IngestionStatus.READY.value
                assert version.parsed_storage_object_key is not None
                assert version.parsed_asset_manifest is not None
                assert version.chunk_storage_object_key is not None
                assert version.chunk_count > 0
                assert version.pending_ocr_count == 0
                keys.extend(
                    [
                        version.parsed_storage_object_key,
                        *version.parsed_asset_manifest,
                        version.chunk_storage_object_key,
                    ]
                )

            normalized_buffer = BytesIO()
            await storage.download_object(
                object_key=keys[1],
                destination=normalized_buffer,
            )
            normalized = json.loads(normalized_buffer.getvalue())
            assert any(
                block["block_type"] == "image" for block in normalized["blocks"]
            )

            image_buffer = BytesIO()
            await storage.download_object(
                object_key=keys[2],
                destination=image_buffer,
            )
            assert image_buffer.getvalue() == ONE_PIXEL_PNG

            chunk_buffer = BytesIO()
            await storage.download_object(
                object_key=keys[3],
                destination=chunk_buffer,
            )
            chunks = json.loads(chunk_buffer.getvalue())
            assert chunks["folder_scope_id"] == folder_id
            assert chunks["chunks"]

            deleted = await service.delete_document(
                knowledge_base_id=knowledge_base_id,
                document_id=document_id,
            )
            assert deleted.cleanup_succeeded == 1
            for object_key in keys:
                with pytest.raises(ObjectStorageUnavailableError):
                    await storage.stat_object(object_key=object_key)
        finally:
            for object_key in reversed(keys):
                await storage.remove_object(object_key=object_key)
            if knowledge_base_id:
                async with database.session() as session:
                    knowledge_base = await session.get(
                        KnowledgeBase,
                        knowledge_base_id,
                    )
                    if knowledge_base is not None:
                        await delete_knowledge_base(
                            session,
                            knowledge_base_id=knowledge_base_id,
                        )
            await database.dispose()

    asyncio.run(scenario())


def test_real_minio_pdf_scan_pipeline_and_cleanup():
    require_services()

    async def scenario() -> None:
        settings = Settings()
        database = Database(settings)
        storage = MinioObjectStorage(settings)
        knowledge_base_id = ""
        keys: list[str] = []
        await storage.initialize()
        try:
            marker = str(uuid4())
            async with database.session() as session:
                creation = await create_knowledge_base(
                    session,
                    name=f"Real PDF worker {marker}",
                )
                child = await create_folder(
                    session,
                    knowledge_base_id=creation.knowledge_base.id,
                    parent_id=creation.root_folder.id,
                    name="PDF pages",
                )
                knowledge_base_id = creation.knowledge_base.id
                folder_id = child.folder.id

            service = DocumentService(
                database=database,
                storage=storage,
                max_upload_bytes=settings.document_max_upload_bytes,
            )
            created = await service.create_document(
                knowledge_base_id=knowledge_base_id,
                folder_id=folder_id,
                upload=prepare_upload_from_bytes(
                    filename="真实扫描页.pdf",
                    content_type="application/pdf",
                    content=build_pdf(with_text=False, full_page_image=True),
                ),
                created_by="integration-test",
            )
            keys.append(created.version.storage_object_key)

            worker = IngestionWorker(
                queue=IngestionJobQueue(
                    database=database,
                    lease_seconds=settings.ingestion_worker_lease_seconds,
                    retry_base_seconds=settings.ingestion_worker_retry_base_seconds,
                ),
                storage=storage,
                parsers=ParserRegistry([PdfParser()]),
                spool_max_bytes=settings.ingestion_worker_spool_max_bytes,
                ocr_provider=FakeOcrProvider(),
            )
            result = await worker.run_once(worker_id="real-minio-pdf-worker")
            assert result.status is WorkerRunStatus.SUCCEEDED

            async with database.session() as session:
                version = await session.get(DocumentVersion, created.version.id)
                assert version is not None
                assert version.parsed_storage_object_key is not None
                assert version.parsed_asset_manifest is not None
                assert version.chunk_storage_object_key is not None
                assert version.chunk_count == 1
                assert version.pending_ocr_count == 0
                assert version.completed_ocr_count == 1
                assert version.ocr_provider == "fake-ocr"
                keys.extend(
                    [
                        version.parsed_storage_object_key,
                        *version.parsed_asset_manifest,
                        version.chunk_storage_object_key,
                    ]
                )

            normalized_buffer = BytesIO()
            await storage.download_object(
                object_key=keys[1],
                destination=normalized_buffer,
            )
            normalized = json.loads(normalized_buffer.getvalue())
            assert normalized["pages"][0]["ocr_required"] is True
            assert normalized["blocks"][0]["image"]["ocr_status"] == "COMPLETED"
            assert normalized["blocks"][0]["text"] == "权限 OCR 已完成"
            assert normalized["blocks"][0]["source"]["bbox"] == [
                0.0,
                0.0,
                612.0,
                792.0,
            ]

            image_buffer = BytesIO()
            await storage.download_object(
                object_key=keys[2],
                destination=image_buffer,
            )
            assert image_buffer.getvalue().startswith(b"\x89PNG")

            chunk_buffer = BytesIO()
            await storage.download_object(
                object_key=keys[3],
                destination=chunk_buffer,
            )
            chunks = json.loads(chunk_buffer.getvalue())
            assert chunks["folder_scope_id"] == folder_id
            assert chunks["chunks"][0]["text"] == "权限 OCR 已完成"

            deleted = await service.delete_document(
                knowledge_base_id=knowledge_base_id,
                document_id=created.document.id,
            )
            assert deleted.cleanup_succeeded == 1
            for object_key in keys:
                with pytest.raises(ObjectStorageUnavailableError):
                    await storage.stat_object(object_key=object_key)
        finally:
            for object_key in reversed(keys):
                await storage.remove_object(object_key=object_key)
            if knowledge_base_id:
                async with database.session() as session:
                    knowledge_base = await session.get(
                        KnowledgeBase,
                        knowledge_base_id,
                    )
                    if knowledge_base is not None:
                        await delete_knowledge_base(
                            session,
                            knowledge_base_id=knowledge_base_id,
                        )
            await database.dispose()

    asyncio.run(scenario())
