import asyncio
import os
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.core.database import Database
from app.modules.document.models import (
    Document,
    DocumentVersion,
    IngestionJob,
    IngestionJobStatus,
    IngestionJobType,
    IngestionStatus,
    IndexingStatus,
)
from app.modules.ingestion.queue import IndexArtifact, IngestionJobQueue
from app.modules.knowledge.models import KnowledgeBase
from app.modules.knowledge.service import (
    create_folder,
    create_knowledge_base,
    delete_knowledge_base,
)


pytestmark = pytest.mark.integration


def require_database() -> None:
    if os.getenv("RAG_RUN_DB_TESTS") != "1":
        pytest.skip("set RAG_RUN_DB_TESTS=1 to run MySQL integration tests")


def test_latest_version_publishes_atomically_and_failed_newer_version_keeps_old_active():
    require_database()

    async def scenario() -> None:
        database = Database(Settings())
        knowledge_base_id = None
        try:
            async with database.session() as session:
                creation = await create_knowledge_base(
                    session,
                    name=f"active-version-{uuid4().hex}",
                )
                knowledge_base_id = creation.knowledge_base.id
                folder = await create_folder(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    parent_id=creation.root_folder.id,
                    name="发布目录",
                )
                document = Document(
                    knowledge_base_id=knowledge_base_id,
                    folder_id=folder.folder.id,
                    name="发布说明.md",
                    current_version_number=2,
                )
                session.add(document)
                await session.flush()
                first = DocumentVersion(
                    knowledge_base_id=knowledge_base_id,
                    document_id=document.id,
                    version_number=1,
                    original_filename="发布说明-v1.md",
                    file_extension="md",
                    content_type="text/markdown",
                    size_bytes=10,
                    sha256="a" * 64,
                    storage_bucket="test",
                    storage_object_key=f"{document.id}/v1.md",
                    ingestion_status=IngestionStatus.READY.value,
                    indexing_status=IndexingStatus.READY.value,
                    embedding_provider="test",
                    embedding_model="test-model",
                    embedding_dimension=3,
                    index_revision="v1",
                    indexed_point_count=1,
                    created_by="test",
                )
                second = DocumentVersion(
                    knowledge_base_id=knowledge_base_id,
                    document_id=document.id,
                    version_number=2,
                    original_filename="发布说明-v2.md",
                    file_extension="md",
                    content_type="text/markdown",
                    size_bytes=12,
                    sha256="b" * 64,
                    storage_bucket="test",
                    storage_object_key=f"{document.id}/v2.md",
                    ingestion_status=IngestionStatus.READY.value,
                    indexing_status=IndexingStatus.PENDING.value,
                    chunk_storage_bucket="test",
                    chunk_storage_object_key=f"{document.id}/v2.chunks.json",
                    chunk_sha256="c" * 64,
                    chunk_schema_version=1,
                    chunk_count=2,
                    created_by="test",
                )
                session.add_all([first, second])
                await session.flush()
                document.active_version_id = first.id
                index_job = IngestionJob(
                    knowledge_base_id=knowledge_base_id,
                    document_id=document.id,
                    document_version_id=second.id,
                    job_type=IngestionJobType.INDEX.value,
                )
                session.add(index_job)
                await session.flush()
                document_id = document.id
                first_id = first.id
                second_id = second.id

            queue = IngestionJobQueue(
                database=database,
                lease_seconds=60,
                retry_base_seconds=1,
            )
            claimed = await queue.claim_next(
                worker_id="active-version-index",
                allowed_job_types=frozenset({IngestionJobType.INDEX}),
            )
            assert claimed is not None and claimed.document_version_id == second_id
            await queue.succeed(
                job_id=claimed.id,
                worker_id="active-version-index",
                artifact=IndexArtifact(
                    provider="test",
                    model="test-model",
                    dimension=3,
                    revision="v2",
                    point_count=2,
                ),
            )

            async with database.session() as session:
                document = await session.get(Document, document_id)
                second = await session.get(DocumentVersion, second_id)
                assert document is not None and second is not None
                assert document.active_version_id == second_id
                assert second.indexing_status == IndexingStatus.READY.value
                cleanup = await session.scalar(
                    select(IngestionJob).where(
                        IngestionJob.document_version_id == first_id,
                        IngestionJob.job_type == IngestionJobType.DELETE_INDEX.value,
                    )
                )
                assert cleanup is not None
                assert cleanup.status == IngestionJobStatus.PENDING.value

                third = DocumentVersion(
                    knowledge_base_id=knowledge_base_id,
                    document_id=document_id,
                    version_number=3,
                    original_filename="发布说明-v3.md",
                    file_extension="md",
                    content_type="text/markdown",
                    size_bytes=14,
                    sha256="d" * 64,
                    storage_bucket="test",
                    storage_object_key=f"{document_id}/v3.md",
                    ingestion_status=IngestionStatus.READY.value,
                    indexing_status=IndexingStatus.PENDING.value,
                    chunk_storage_bucket="test",
                    chunk_storage_object_key=f"{document_id}/v3.chunks.json",
                    chunk_sha256="e" * 64,
                    chunk_schema_version=1,
                    chunk_count=2,
                    created_by="test",
                )
                session.add(third)
                await session.flush()
                document.current_version_number = 3
                session.add(
                    IngestionJob(
                        knowledge_base_id=knowledge_base_id,
                        document_id=document_id,
                        document_version_id=third.id,
                        job_type=IngestionJobType.INDEX.value,
                        max_attempts=1,
                    )
                )
                third_id = third.id

            claimed = await queue.claim_next(
                worker_id="failed-version-index",
                allowed_job_types=frozenset({IngestionJobType.INDEX}),
            )
            assert claimed is not None and claimed.document_version_id == third_id
            failed = await queue.fail(
                job_id=claimed.id,
                worker_id="failed-version-index",
                error="embedding provider unavailable",
            )
            assert failed.will_retry is False
            async with database.session() as session:
                document = await session.get(Document, document_id)
                assert document is not None
                assert document.current_version_number == 3
                assert document.active_version_id == second_id
        finally:
            if knowledge_base_id is not None:
                async with database.session() as session:
                    if await session.get(KnowledgeBase, knowledge_base_id) is not None:
                        await delete_knowledge_base(
                            session,
                            knowledge_base_id=knowledge_base_id,
                        )
            await database.dispose()

    asyncio.run(scenario())
