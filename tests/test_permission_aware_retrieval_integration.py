import asyncio
import os
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.core.database import Database
from app.core.http_json import AsyncJsonHttpClient
from app.core.models import new_uuid
from app.modules.document.models import (
    Document,
    DocumentVersion,
    IngestionStatus,
    IndexingStatus,
)
from app.modules.identity.service import create_user, delete_user
from app.modules.knowledge.models import KnowledgeBase
from app.modules.knowledge.service import (
    create_folder,
    create_knowledge_base,
    delete_knowledge_base,
)
from app.modules.permission.service import grant_user_folder, revoke_user_folder
from app.modules.retrieval.embedding import EmbeddingDescriptor
from app.modules.retrieval.qdrant import QdrantVectorStore, VectorPoint
from app.modules.retrieval.rerank import RerankResult
from app.modules.retrieval.service import PermissionAwareRetrievalService
from app.modules.retrieval.sparse import HashedSparseEncoder


pytestmark = [pytest.mark.integration, pytest.mark.qdrant_integration]


class FakeEmbedding:
    descriptor = EmbeddingDescriptor("test", "test-model", 3, "test-rev")

    def __init__(self) -> None:
        self.query_count = 0

    async def embed_query(self, text: str):
        self.query_count += 1
        return (1.0, 0.0, 0.0)


class RecordingReranker:
    model = "recording-reranker"

    def __init__(self) -> None:
        self.calls = []

    async def rerank(self, *, query, documents, top_n):
        self.calls.append((query, tuple(documents), top_n))
        ranked = sorted(
            range(len(documents)),
            key=lambda index: (documents[index] == query, documents[index]),
            reverse=True,
        )
        return tuple(
            RerankResult(index=index, score=1.0 - rank * 0.1)
            for rank, index in enumerate(ranked[:top_n])
        )


def payload(
    *,
    point_id: str,
    knowledge_base_id: str,
    folder_id: str,
    document_id: str,
    version_id: str,
    source_sha256: str,
    text: str,
):
    import hashlib

    return {
        "knowledge_base_id": knowledge_base_id,
        "folder_scope_id": folder_id,
        "document_id": document_id,
        "document_version_id": version_id,
        "chunk_id": point_id,
        "ordinal": 0,
        "text": text,
        "text_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "heading_path": ["测试"],
        "source_refs": [
            {
                "block_id": "block-1",
                "block_type": "paragraph",
                "text_start": 0,
                "text_end": len(text),
                "source": {"page_number": 1},
            }
        ],
        "source_sha256": source_sha256,
        "embedding_provider": "test",
        "embedding_model": "test-model",
        "index_revision": "test-rev",
    }


def test_qdrant_scope_filter_and_mysql_candidate_recheck_enforce_revocation():
    if os.getenv("RAG_RUN_DB_TESTS") != "1":
        pytest.skip("set RAG_RUN_DB_TESTS=1 to run MySQL integration tests")
    if os.getenv("RAG_RUN_QDRANT_TESTS") != "1":
        pytest.skip("set RAG_RUN_QDRANT_TESTS=1 to run Qdrant integration tests")

    async def scenario() -> None:
        settings = Settings()
        database = Database(settings)
        collection = f"permission_test_{uuid4().hex}"
        vector_store = QdrantVectorStore(
            url=settings.qdrant_url,
            collection=collection,
            timeout_seconds=settings.qdrant_timeout_seconds,
        )
        embedding = FakeEmbedding()
        reranker = RecordingReranker()
        service = PermissionAwareRetrievalService(
            database=database,
            embedding_provider=embedding,
            vector_store=vector_store,
            candidate_multiplier=5,
            max_candidates=50,
            rerank_provider=reranker,
        )
        knowledge_base_id: str | None = None
        user_id: str | None = None
        try:
            async with database.session() as session:
                kb = await create_knowledge_base(
                    session,
                    name=f"retrieval-{uuid4().hex}",
                )
                knowledge_base_id = kb.knowledge_base.id
                allowed_folder = await create_folder(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    parent_id=kb.root_folder.id,
                    name="研发",
                )
                denied_folder = await create_folder(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    parent_id=kb.root_folder.id,
                    name="财务",
                )
                user = await create_user(
                    session,
                    username=f"retrieval-{uuid4().hex}",
                    display_name="检索用户",
                )
                user_id = user.id
                await grant_user_folder(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    folder_id=allowed_folder.folder.id,
                    user_id=user.id,
                    granted_by="integration-test",
                )

                allowed_document_id = new_uuid()
                allowed_version_id = new_uuid()
                denied_document_id = new_uuid()
                denied_version_id = new_uuid()
                session.add_all(
                    [
                        Document(
                            id=allowed_document_id,
                            knowledge_base_id=knowledge_base_id,
                            folder_id=allowed_folder.folder.id,
                            name="研发计划.md",
                            current_version_number=1,
                        ),
                        Document(
                            id=denied_document_id,
                            knowledge_base_id=knowledge_base_id,
                            folder_id=denied_folder.folder.id,
                            name="财务预算.md",
                            current_version_number=1,
                        ),
                    ]
                )
                await session.flush()
                session.add_all(
                    [
                        DocumentVersion(
                            id=allowed_version_id,
                            knowledge_base_id=knowledge_base_id,
                            document_id=allowed_document_id,
                            version_number=1,
                            original_filename="研发计划.md",
                            file_extension="md",
                            content_type="text/markdown",
                            size_bytes=10,
                            sha256="a" * 64,
                            storage_bucket="test",
                            storage_object_key=f"{allowed_version_id}.md",
                            ingestion_status=IngestionStatus.READY.value,
                            indexing_status=IndexingStatus.READY.value,
                            embedding_provider="test",
                            embedding_model="test-model",
                            embedding_dimension=3,
                            index_revision="test-rev",
                            indexed_point_count=1,
                            created_by="integration-test",
                        ),
                        DocumentVersion(
                            id=denied_version_id,
                            knowledge_base_id=knowledge_base_id,
                            document_id=denied_document_id,
                            version_number=1,
                            original_filename="财务预算.md",
                            file_extension="md",
                            content_type="text/markdown",
                            size_bytes=10,
                            sha256="b" * 64,
                            storage_bucket="test",
                            storage_object_key=f"{denied_version_id}.md",
                            ingestion_status=IngestionStatus.READY.value,
                            indexing_status=IndexingStatus.READY.value,
                            embedding_provider="test",
                            embedding_model="test-model",
                            embedding_dimension=3,
                            index_revision="test-rev",
                            indexed_point_count=1,
                            created_by="integration-test",
                        ),
                    ]
                )
                await session.flush()
                allowed_document = await session.get(Document, allowed_document_id)
                denied_document = await session.get(Document, denied_document_id)
                assert allowed_document is not None and denied_document is not None
                allowed_document.active_version_id = allowed_version_id
                denied_document.active_version_id = denied_version_id

            await vector_store.ensure_collection(dimension=3)
            sparse_encoder = HashedSparseEncoder()
            allowed_point_id = str(uuid4())
            lexical_point_id = str(uuid4())
            denied_point_id = str(uuid4())
            orphan_point_id = str(uuid4())
            await vector_store.upsert_points(
                (
                    VectorPoint(
                        id=allowed_point_id,
                        vector=(1.0, 0.0, 0.0),
                        sparse_vector=sparse_encoder.encode("普通项目说明"),
                        payload=payload(
                            point_id=allowed_point_id,
                            knowledge_base_id=knowledge_base_id,
                            folder_id=allowed_folder.folder.id,
                            document_id=allowed_document_id,
                            version_id=allowed_version_id,
                            source_sha256="a" * 64,
                            text="项目 A 十月交付。",
                        ),
                    ),
                    VectorPoint(
                        id=lexical_point_id,
                        vector=(0.8, 0.2, 0.0),
                        sparse_vector=sparse_encoder.encode(
                            "项目什么时候交付？十月交付。"
                        ),
                        payload=payload(
                            point_id=lexical_point_id,
                            knowledge_base_id=knowledge_base_id,
                            folder_id=allowed_folder.folder.id,
                            document_id=allowed_document_id,
                            version_id=allowed_version_id,
                            source_sha256="a" * 64,
                            text="项目什么时候交付？十月交付。",
                        ),
                    ),
                    VectorPoint(
                        id=denied_point_id,
                        vector=(1.0, 0.0, 0.0),
                        sparse_vector=sparse_encoder.encode("财务预算"),
                        payload=payload(
                            point_id=denied_point_id,
                            knowledge_base_id=knowledge_base_id,
                            folder_id=denied_folder.folder.id,
                            document_id=denied_document_id,
                            version_id=denied_version_id,
                            source_sha256="b" * 64,
                            text="不可见的财务预算。",
                        ),
                    ),
                    VectorPoint(
                        id=orphan_point_id,
                        vector=(1.0, 0.0, 0.0),
                        sparse_vector=sparse_encoder.encode("孤儿记录"),
                        payload=payload(
                            point_id=orphan_point_id,
                            knowledge_base_id=knowledge_base_id,
                            folder_id=allowed_folder.folder.id,
                            document_id=str(uuid4()),
                            version_id=str(uuid4()),
                            source_sha256="c" * 64,
                            text="应被 MySQL 二次校验拒绝。",
                        ),
                    ),
                )
            )

            result = await service.search(
                knowledge_base_id=knowledge_base_id,
                user_id=user.id,
                query="项目什么时候交付？",
                limit=8,
            )
            assert result.chunks[0].text == "项目什么时候交付？十月交付。"
            assert {chunk.document_id for chunk in result.chunks} == {
                allowed_document_id
            }
            assert result.vector_candidate_count == 3
            assert result.rejected_candidate_count == 1
            assert result.retrieval_mode == "hybrid_rrf_rerank"
            assert result.rerank_model == "recording-reranker"
            assert len(reranker.calls) == 1
            reranked_documents = reranker.calls[0][1]
            assert "不可见的财务预算。" not in reranked_documents
            assert "应被 MySQL 二次校验拒绝。" not in reranked_documents
            assert set(reranked_documents) == {
                "项目 A 十月交付。",
                "项目什么时候交付？十月交付。",
            }
            assert denied_document_id not in {
                chunk.document_id for chunk in result.chunks
            }

            async with database.session() as session:
                revoked = await revoke_user_folder(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    folder_id=allowed_folder.folder.id,
                    user_id=user.id,
                )
            after_revoke = await service.search(
                knowledge_base_id=knowledge_base_id,
                user_id=user.id,
                query="项目什么时候交付？",
                limit=8,
            )
            assert after_revoke.permission_version == revoked.versions.permission_version
            assert after_revoke.allowed_folder_ids == ()
            assert after_revoke.chunks == ()
            assert embedding.query_count == 1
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
