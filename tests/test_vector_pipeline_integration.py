import asyncio
import os
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.core.database import Database
from app.core.http_json import AsyncJsonHttpClient
from app.modules.document.models import DocumentVersion, IndexingStatus
from app.modules.document.service import DocumentService, prepare_upload_from_bytes
from app.modules.document.storage import MinioObjectStorage
from app.modules.identity.service import create_user, delete_user
from app.modules.ingestion.chunking import StructureAwareChunker
from app.modules.ingestion.parsers import MarkdownParser, ParserRegistry
from app.modules.ingestion.queue import IngestionJobQueue
from app.modules.ingestion.worker import IngestionWorker, WorkerRunStatus
from app.modules.knowledge.models import KnowledgeBase
from app.modules.knowledge.service import (
    create_folder,
    create_knowledge_base,
    delete_knowledge_base,
)
from app.modules.permission.service import grant_user_folder
from app.modules.retrieval.embedding import EmbeddingDescriptor
from app.modules.retrieval.indexing import IndexingConfiguration, IndexingWorker
from app.modules.retrieval.qdrant import QdrantVectorStore
from app.modules.retrieval.service import PermissionAwareRetrievalService


pytestmark = [
    pytest.mark.integration,
    pytest.mark.minio_integration,
    pytest.mark.qdrant_integration,
]


class DeterministicTestEmbedding:
    descriptor = EmbeddingDescriptor("test-http", "pipeline-model", 3, "pipeline-v1")

    async def embed_documents(self, texts):
        return tuple((1.0, 0.0, 0.0) for _ in texts)

    async def embed_query(self, text: str):
        return (1.0, 0.0, 0.0)


def test_upload_chunk_index_retrieve_and_vector_delete_pipeline():
    if os.getenv("RAG_RUN_DB_TESTS") != "1":
        pytest.skip("set RAG_RUN_DB_TESTS=1 to run MySQL integration tests")
    if os.getenv("RAG_RUN_MINIO_TESTS") != "1":
        pytest.skip("set RAG_RUN_MINIO_TESTS=1 to run MinIO integration tests")
    if os.getenv("RAG_RUN_QDRANT_TESTS") != "1":
        pytest.skip("set RAG_RUN_QDRANT_TESTS=1 to run Qdrant integration tests")

    async def scenario() -> None:
        settings = Settings()
        database = Database(settings)
        storage = MinioObjectStorage(settings)
        collection = f"pipeline_test_{uuid4().hex}"
        vector_store = QdrantVectorStore(
            url=settings.qdrant_url,
            collection=collection,
            timeout_seconds=settings.qdrant_timeout_seconds,
        )
        queue = IngestionJobQueue(
            database=database,
            lease_seconds=30,
            retry_base_seconds=1,
        )
        document_service = DocumentService(
            database=database,
            storage=storage,
            max_upload_bytes=settings.document_max_upload_bytes,
            vector_store=vector_store,
        )
        knowledge_base_id: str | None = None
        user_id: str | None = None
        try:
            await storage.initialize()
            async with database.session() as session:
                creation = await create_knowledge_base(
                    session,
                    name=f"pipeline-{uuid4().hex}",
                )
                knowledge_base_id = creation.knowledge_base.id
                folder = await create_folder(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    parent_id=creation.root_folder.id,
                    name="项目 A",
                )
                user = await create_user(
                    session,
                    username=f"pipeline-{uuid4().hex}",
                    display_name="流水线用户",
                )
                user_id = user.id
                await grant_user_folder(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    folder_id=folder.folder.id,
                    user_id=user.id,
                    granted_by="pipeline-test",
                )

            uploaded = await document_service.create_document(
                knowledge_base_id=knowledge_base_id,
                folder_id=folder.folder.id,
                upload=prepare_upload_from_bytes(
                    filename="交付计划.md",
                    content_type="text/markdown",
                    content=(
                        b"# Project A\n\n"
                        b"Project A will be delivered in October 2026."
                    ),
                ),
                created_by="pipeline-test",
            )
            ingestion = IngestionWorker(
                queue=queue,
                storage=storage,
                parsers=ParserRegistry([MarkdownParser()]),
                spool_max_bytes=1024 * 1024,
                chunker=StructureAwareChunker(
                    max_chars=500,
                    overlap_chars=50,
                    max_chunks_per_document=100,
                ),
            )
            ingestion_result = await ingestion.run_once(worker_id="pipeline-ingest")
            assert ingestion_result.status is WorkerRunStatus.SUCCEEDED

            indexing = IndexingWorker(
                queue=queue,
                storage=storage,
                vector_store=vector_store,
                embedding_provider=DeterministicTestEmbedding(),
                configuration=IndexingConfiguration(
                    embedding_batch_size=8,
                    upsert_batch_size=8,
                    max_artifact_bytes=1024 * 1024,
                ),
            )
            index_result = await indexing.run_once(worker_id="pipeline-index")
            assert index_result.status is WorkerRunStatus.SUCCEEDED
            assert await vector_store.count_document_version(
                knowledge_base_id=knowledge_base_id,
                document_id=uploaded.document.id,
                document_version_id=uploaded.version.id,
            ) >= 1

            async with database.session() as session:
                indexed_version = await session.get(DocumentVersion, uploaded.version.id)
                assert indexed_version is not None
                assert indexed_version.indexing_status == IndexingStatus.READY.value
                assert indexed_version.indexed_point_count >= 1

            retrieval = PermissionAwareRetrievalService(
                database=database,
                embedding_provider=DeterministicTestEmbedding(),
                vector_store=vector_store,
                candidate_multiplier=5,
                max_candidates=50,
            )
            result = await retrieval.search(
                knowledge_base_id=knowledge_base_id,
                user_id=user.id,
                query="When will Project A be delivered?",
                limit=8,
            )
            assert len(result.chunks) >= 1
            assert result.chunks[0].document_id == uploaded.document.id
            assert "October 2026" in result.chunks[0].text

            deleted = await document_service.delete_document(
                knowledge_base_id=knowledge_base_id,
                document_id=uploaded.document.id,
            )
            assert deleted.changed is True
            delete_index_result = await indexing.run_once(
                worker_id="pipeline-index-delete"
            )
            assert delete_index_result.status is WorkerRunStatus.SUCCEEDED
            remaining = await vector_store.query(
                vector=(1.0, 0.0, 0.0),
                knowledge_base_id=knowledge_base_id,
                allowed_folder_ids=(folder.folder.id,),
                limit=10,
            )
            assert remaining == ()
        finally:
            try:
                await AsyncJsonHttpClient().request(
                    method="DELETE",
                    url=f"{settings.qdrant_url}/collections/{collection}",
                    timeout_seconds=settings.qdrant_timeout_seconds,
                )
            except Exception:
                pass
            if knowledge_base_id is not None:
                try:
                    await document_service.remove_knowledge_base_objects(
                        knowledge_base_id=knowledge_base_id
                    )
                except Exception:
                    pass
                async with database.session() as session:
                    if await session.get(KnowledgeBase, knowledge_base_id) is not None:
                        await delete_knowledge_base(
                            session,
                            knowledge_base_id=knowledge_base_id,
                        )
            if user_id is not None:
                async with database.session() as session:
                    await delete_user(session, user_id=user_id)
            await database.dispose()

    asyncio.run(scenario())
