import asyncio
import os
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.core.config import Settings
from app.core.database import Database
from app.core.models import new_uuid
from app.modules.agent.service import AgenticRagService
from app.modules.demo.models import AuditLog
from app.modules.demo.service import DemoService, ResourceNotFoundError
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
from app.modules.retrieval.service import RetrievalResult, RetrievedChunk


pytestmark = pytest.mark.integration


class FakeAuthorizedRetrieval:
    def __init__(self, *, permission_version: int, chunk: RetrievedChunk) -> None:
        self.permission_version = permission_version
        self.chunk = chunk
        self.calls = []

    async def search(self, **kwargs):
        self.calls.append(kwargs)
        return RetrievalResult(
            knowledge_base_id=kwargs["knowledge_base_id"],
            user_id=kwargs["user_id"],
            query=kwargs["query"],
            permission_version=self.permission_version,
            allowed_folder_ids=tuple(kwargs["routed_folder_ids"]),
            chunks=(self.chunk,),
            vector_candidate_count=2,
            rejected_candidate_count=1,
            permission_changed_during_query=False,
            retrieval_mode="hybrid_rrf_rerank",
            rerank_model="fake-reranker",
        )


class RecordingLlm:
    model = "fake-grounded-llm"

    def __init__(self) -> None:
        self.calls = []

    async def generate_answer(self, *, question, evidence):
        self.calls.append((question, tuple(evidence)))
        return "项目将在十月交付。[1]"


def test_demo_agent_routes_only_allowed_scopes_persists_audit_and_rechecks_citation():
    if os.getenv("RAG_RUN_DB_TESTS") != "1":
        pytest.skip("set RAG_RUN_DB_TESTS=1 to run MySQL integration tests")

    async def scenario() -> None:
        database = Database(Settings())
        knowledge_base_id = None
        user_id = None
        request_id = f"demo-agent-{uuid4().hex}"
        try:
            async with database.session() as session:
                kb = await create_knowledge_base(
                    session,
                    name=f"demo-agent-{uuid4().hex}",
                )
                knowledge_base_id = kb.knowledge_base.id
                allowed = await create_folder(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    parent_id=kb.root_folder.id,
                    name="研发项目",
                )
                denied = await create_folder(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    parent_id=kb.root_folder.id,
                    name="秘密财务",
                )
                user = await create_user(
                    session,
                    username=f"demo-agent-{uuid4().hex}",
                    display_name="研发用户",
                )
                user_id = user.id
                grant = await grant_user_folder(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    folder_id=allowed.folder.id,
                    user_id=user.id,
                    granted_by="integration-test",
                )
                document_id = new_uuid()
                version_id = new_uuid()
                session.add(
                    Document(
                        id=document_id,
                        knowledge_base_id=knowledge_base_id,
                        folder_id=allowed.folder.id,
                        name="交付计划.md",
                        current_version_number=1,
                    )
                )
                await session.flush()
                session.add(
                    DocumentVersion(
                        id=version_id,
                        knowledge_base_id=knowledge_base_id,
                        document_id=document_id,
                        version_number=1,
                        original_filename="交付计划.md",
                        file_extension="md",
                        content_type="text/markdown",
                        size_bytes=20,
                        sha256="a" * 64,
                        storage_bucket="test",
                        storage_object_key=f"{version_id}.md",
                        ingestion_status=IngestionStatus.READY.value,
                        indexing_status=IndexingStatus.READY.value,
                        embedding_provider="test",
                        embedding_model="test-model",
                        embedding_dimension=3,
                        index_revision="test-rev",
                        indexed_point_count=1,
                        created_by="integration-test",
                    )
                )
                await session.flush()
                document = await session.get(Document, document_id)
                assert document is not None
                document.active_version_id = version_id

            chunk = RetrievedChunk(
                chunk_id=str(uuid4()),
                score=0.98,
                text="项目将在十月交付。",
                text_sha256="b" * 64,
                ordinal=0,
                heading_path=("交付计划",),
                source_refs=(
                    {
                        "block_id": "block-1",
                        "block_type": "paragraph",
                        "text_start": 0,
                        "text_end": 10,
                        "source": {"page_number": 3},
                    },
                ),
                knowledge_base_id=knowledge_base_id,
                folder_scope_id=allowed.folder.id,
                document_id=document_id,
                document_version_id=version_id,
                document_name="交付计划.md",
                version_number=1,
                fusion_score=0.04,
                rerank_score=0.98,
            )
            retrieval = FakeAuthorizedRetrieval(
                permission_version=grant.versions.permission_version,
                chunk=chunk,
            )
            llm = RecordingLlm()
            agent = AgenticRagService(
                database=database,
                retrieval_service=retrieval,
                llm_provider=llm,
                max_steps=5,
                route_max_scopes=5,
                max_evidence=8,
                sparse_hash_space=65_536,
            )
            demo = DemoService(
                database=database,
                agent_service=agent,
                session_ttl_seconds=3600,
                citation_ttl_seconds=3600,
            )
            demo_session = await demo.create_session(
                knowledge_base_id=knowledge_base_id,
                user_id=user_id,
            )
            visible = await demo.visible_folders(session_id=demo_session.session_id)
            assert [item["name"] for item in visible["items"]] == ["研发项目"]

            result = await demo.answer(
                session_id=demo_session.session_id,
                question="研发项目什么时候交付？",
                request_id=request_id,
            )

            assert result.answer.answer == "项目将在十月交付。[1]"
            assert [scope.name for scope in result.answer.routed_scopes] == ["研发项目"]
            assert retrieval.calls[0]["routed_folder_ids"] == (allowed.folder.id,)
            assert "秘密财务" not in repr(llm.calls)
            assert [item.text for item in llm.calls[0][1]] == ["项目将在十月交付。"]
            assert len(result.citations) == 1
            citation = await demo.citation(
                session_id=demo_session.session_id,
                citation_id=result.citations[0].citation_id,
            )
            assert citation.document_name == "交付计划.md"
            assert citation.location["page_number"] == 3

            async with database.session() as session:
                audit = await session.scalar(
                    select(AuditLog).where(AuditLog.request_id == request_id)
                )
                assert audit is not None
                assert audit.decision == "ANSWERED"
                assert audit.question_sha256 is not None
                assert audit.referenced_document_ids == [document_id]
                assert "项目将在十月交付" not in repr(audit.detail)

            async with database.session() as session:
                await revoke_user_folder(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    folder_id=allowed.folder.id,
                    user_id=user_id,
                )
            with pytest.raises(ResourceNotFoundError):
                await demo.citation(
                    session_id=demo_session.session_id,
                    citation_id=result.citations[0].citation_id,
                )
        finally:
            async with database.session() as session:
                await session.execute(
                    delete(AuditLog).where(AuditLog.request_id == request_id)
                )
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
