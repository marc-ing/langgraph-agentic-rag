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
from app.modules.document.storage import DownloadedObject, StoredObject
from app.modules.ingestion.doc_converter import ConvertedDocument, DocParser
from app.modules.ingestion.parsers import ParseSource, ParserRegistry
from app.modules.ingestion.queue import IngestionJobQueue
from app.modules.ingestion.worker import IngestionWorker, WorkerRunStatus
from app.modules.knowledge.models import KnowledgeBase
from app.modules.knowledge.service import (
    create_folder,
    create_knowledge_base,
    delete_knowledge_base,
)
from tests.doc_fixture import build_legacy_doc_stub
from tests.docx_fixture import build_docx_with_image


pytestmark = pytest.mark.integration


def require_database() -> None:
    if os.getenv("RAG_RUN_DB_TESTS") != "1":
        pytest.skip("set RAG_RUN_DB_TESTS=1 to run MySQL integration tests")


class FakeObjectStorage:
    bucket = "doc-conversion-test"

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
        data,
        length: int,
        content_type: str,
        metadata: dict[str, str] | None = None,
    ) -> StoredObject:
        self.objects[object_key] = data.read(length)
        return StoredObject(self.bucket, object_key, "etag", None)

    async def download_object(self, *, object_key: str, destination):
        content = self.objects[object_key]
        destination.write(content)
        destination.seek(0)
        return DownloadedObject(self.bucket, object_key, len(content))

    async def remove_object(self, *, object_key: str) -> None:
        self.objects.pop(object_key, None)


class FakeIsolatedDocConverter:
    name = "fake-isolated-converter"

    def convert(self, content: bytes, *, source: ParseSource) -> ConvertedDocument:
        assert content.startswith(bytes.fromhex("D0CF11E0A1B11AE1"))
        assert source.original_filename == "历史权限方案.doc"
        return ConvertedDocument(
            content=build_docx_with_image(),
            extension="docx",
        )


def test_doc_worker_converts_normalizes_and_cleans_every_object():
    require_database()

    async def scenario() -> None:
        settings = Settings()
        database = Database(settings)
        storage = FakeObjectStorage()
        knowledge_base_id = ""
        document_id = ""
        try:
            marker = str(uuid4())
            async with database.session() as session:
                creation = await create_knowledge_base(
                    session,
                    name=f"DOC conversion {marker}",
                )
                child = await create_folder(
                    session,
                    knowledge_base_id=creation.knowledge_base.id,
                    parent_id=creation.root_folder.id,
                    name="Legacy DOC",
                )
                knowledge_base_id = creation.knowledge_base.id
                folder_id = child.folder.id

            service = DocumentService(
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
                parsers=ParserRegistry(
                    [
                        DocParser(
                            converter=FakeIsolatedDocConverter(),
                            max_input_bytes=settings.document_max_upload_bytes,
                            max_output_bytes=settings.document_max_upload_bytes * 2,
                        )
                    ]
                ),
                spool_max_bytes=settings.ingestion_worker_spool_max_bytes,
            )
            created = await service.create_document(
                knowledge_base_id=knowledge_base_id,
                folder_id=folder_id,
                upload=prepare_upload_from_bytes(
                    filename="历史权限方案.doc",
                    content_type="application/msword",
                    content=build_legacy_doc_stub(),
                ),
                created_by="integration-test",
            )
            document_id = created.document.id

            result = await worker.run_once(worker_id="doc-conversion-worker")
            assert result.status is WorkerRunStatus.SUCCEEDED

            async with database.session() as session:
                version = await session.get(DocumentVersion, created.version.id)
                assert version is not None
                assert version.ingestion_status == IngestionStatus.READY.value
                assert version.parser_tool == "convert_doc"
                assert version.parsed_storage_object_key is not None
                assert version.parsed_asset_manifest is not None
                assert len(version.parsed_asset_manifest) == 1
                assert version.chunk_storage_object_key is not None
                assert version.chunk_count > 0
                normalized_key = version.parsed_storage_object_key
                chunk_key = version.chunk_storage_object_key

            normalized = json.loads(storage.objects[normalized_key])
            assert normalized["original_filename"] == "历史权限方案.doc"
            assert normalized["source_content_type"] == "application/msword"
            assert normalized["parser_tool"] == "convert_doc"
            assert normalized["warnings"][0] == (
                "Converted legacy DOC to DOCX with fake-isolated-converter"
            )
            chunks = json.loads(storage.objects[chunk_key])
            assert chunks["folder_scope_id"] == folder_id
            assert chunks["chunks"]
            assert len(storage.objects) == 4

            deleted = await service.delete_document(
                knowledge_base_id=knowledge_base_id,
                document_id=document_id,
            )
            assert deleted.cleanup_succeeded == 1
            assert storage.objects == {}
        finally:
            if knowledge_base_id:
                async with database.session() as session:
                    existing = await session.get(KnowledgeBase, knowledge_base_id)
                    if existing is not None:
                        await delete_knowledge_base(
                            session,
                            knowledge_base_id=knowledge_base_id,
                        )
            await database.dispose()

    asyncio.run(scenario())
