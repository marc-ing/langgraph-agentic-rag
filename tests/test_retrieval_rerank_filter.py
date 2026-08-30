import asyncio

from app.modules.retrieval.rerank import RerankResult
from app.modules.retrieval.service import PermissionAwareRetrievalService, RetrievedChunk


class FixedReranker:
    model = "fixed-reranker"

    async def rerank(self, *, query, documents, top_n):
        assert query == "北极星"
        assert top_n == 2
        return (
            RerankResult(index=0, score=0.98),
            RerankResult(index=1, score=0.02),
        )


def chunk(chunk_id: str, text: str) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id,
        score=0.5,
        text=text,
        text_sha256="a" * 64,
        ordinal=0,
        heading_path=(),
        source_refs=(),
        knowledge_base_id="kb",
        folder_scope_id="folder",
        document_id=f"document-{chunk_id}",
        document_version_id=f"version-{chunk_id}",
        document_name=f"{chunk_id}.md",
        version_number=1,
    )


def test_rerank_score_threshold_drops_low_relevance_evidence():
    service = PermissionAwareRetrievalService(
        database=object(),
        embedding_provider=object(),
        vector_store=object(),
        candidate_multiplier=5,
        max_candidates=50,
        rerank_provider=FixedReranker(),
        rerank_min_score=0.20,
    )

    ranked = asyncio.run(
        service._rank_authorized_candidates(
            query="北极星",
            candidates=(chunk("relevant", "北极星内部验证"), chunk("noise", "员工手册")),
            limit=2,
        )
    )

    assert [item.chunk_id for item in ranked] == ["relevant"]
    assert ranked[0].rerank_score == 0.98
