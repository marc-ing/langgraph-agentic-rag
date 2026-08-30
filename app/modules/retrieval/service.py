import hashlib
import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import and_, select

from app.core.database import Database
from app.core.errors import DomainError
from app.modules.document.models import (
    Document,
    DocumentStatus,
    DocumentVersion,
    IngestionStatus,
    IndexingStatus,
)
from app.modules.ingestion.normalized import SourceLocation
from app.modules.permission.service import AuthorizationContext, build_authorization_context
from app.modules.retrieval.embedding import EmbeddingProvider
from app.modules.retrieval.qdrant import VectorSearchResult, VectorStore
from app.modules.retrieval.rerank import RerankProvider
from app.modules.retrieval.sparse import HashedSparseEncoder


class RetrievalUnavailableError(DomainError):
    code = "RETRIEVAL_UNAVAILABLE"


class InvalidRetrievalQueryError(DomainError):
    code = "INVALID_RETRIEVAL_QUERY"


class CandidateSourceRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    block_id: str
    block_type: str
    text_start: int = Field(ge=0)
    text_end: int = Field(gt=0)
    source: SourceLocation


class CandidatePayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    knowledge_base_id: str
    document_id: str
    document_version_id: str
    folder_scope_id: str
    chunk_id: str
    ordinal: int = Field(ge=0)
    text: str = Field(min_length=1)
    text_sha256: str = Field(min_length=64, max_length=64)
    heading_path: tuple[str, ...] = ()
    source_refs: tuple[CandidateSourceRef, ...]
    source_sha256: str = Field(min_length=64, max_length=64)
    embedding_provider: str
    embedding_model: str
    index_revision: str


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: str
    score: float
    text: str
    text_sha256: str
    ordinal: int
    heading_path: tuple[str, ...]
    source_refs: tuple[dict[str, Any], ...]
    knowledge_base_id: str
    folder_scope_id: str
    document_id: str
    document_version_id: str
    document_name: str
    version_number: int
    fusion_score: float | None = None
    rerank_score: float | None = None


@dataclass(frozen=True)
class RetrievalResult:
    knowledge_base_id: str
    user_id: str
    query: str
    permission_version: int
    allowed_folder_ids: tuple[str, ...]
    chunks: tuple[RetrievedChunk, ...]
    vector_candidate_count: int
    rejected_candidate_count: int
    permission_changed_during_query: bool
    retrieval_mode: str = "hybrid_rrf"
    rerank_model: str | None = None


@dataclass(frozen=True)
class _ValidatedCandidates:
    context: AuthorizationContext
    chunks: tuple[RetrievedChunk, ...]
    rejected_count: int


class PermissionAwareRetrievalService:
    """Qdrant pre-filter plus MySQL fail-closed candidate validation."""

    def __init__(
        self,
        *,
        database: Database,
        embedding_provider: EmbeddingProvider,
        vector_store: VectorStore,
        candidate_multiplier: int,
        max_candidates: int,
        rerank_provider: RerankProvider | None = None,
        rerank_max_candidates: int = 50,
        rerank_min_score: float = 0.20,
        sparse_hash_space: int = 1_048_576,
    ) -> None:
        if (
            candidate_multiplier <= 0
            or max_candidates <= 0
            or rerank_max_candidates <= 0
            or not 0 <= rerank_min_score <= 1
        ):
            raise ValueError("Retrieval candidate limits and Rerank score threshold are invalid")
        self._database = database
        self._embedding = embedding_provider
        self._vector_store = vector_store
        self._candidate_multiplier = candidate_multiplier
        self._max_candidates = max_candidates
        self._reranker = rerank_provider
        self._rerank_max_candidates = rerank_max_candidates
        self._rerank_min_score = rerank_min_score
        self._sparse_encoder = HashedSparseEncoder(hash_space=sparse_hash_space)

    async def search(
        self,
        *,
        knowledge_base_id: str,
        user_id: str,
        query: str,
        limit: int,
        routed_folder_ids: Sequence[str] | None = None,
    ) -> RetrievalResult:
        normalized_query = query.strip()
        if not normalized_query or len(normalized_query) > 4_000:
            raise InvalidRetrievalQueryError("Query must contain 1 to 4000 characters")
        if limit <= 0 or limit > 20:
            raise InvalidRetrievalQueryError("Retrieval limit must be between 1 and 20")

        async with self._database.session() as session:
            initial_context = self._restrict_context(
                await build_authorization_context(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    user_id=user_id,
                ),
                routed_folder_ids,
            )
        if not initial_context.allowed_folder_ids:
            return RetrievalResult(
                knowledge_base_id=knowledge_base_id,
                user_id=user_id,
                query=normalized_query,
                permission_version=initial_context.permission_version,
                allowed_folder_ids=(),
                chunks=(),
                vector_candidate_count=0,
                rejected_candidate_count=0,
                permission_changed_during_query=False,
                retrieval_mode=self._retrieval_mode,
                rerank_model=self._reranker.model if self._reranker else None,
            )

        query_vector = await self._embedding.embed_query(normalized_query)
        sparse_query = self._sparse_encoder.encode(normalized_query)
        candidate_limit = min(
            max(limit * self._candidate_multiplier, limit),
            self._max_candidates,
        )
        context = initial_context
        permission_changed = False
        latest_candidates: tuple[VectorSearchResult, ...] = ()
        validated: _ValidatedCandidates | None = None
        for attempt in range(2):
            latest_candidates = await self._vector_store.query(
                vector=query_vector,
                sparse_vector=sparse_query,
                knowledge_base_id=knowledge_base_id,
                allowed_folder_ids=context.allowed_folder_ids,
                limit=candidate_limit,
            )
            validated = await self._validate_candidates(
                knowledge_base_id=knowledge_base_id,
                user_id=user_id,
                candidates=latest_candidates,
                result_limit=candidate_limit,
                routed_folder_ids=routed_folder_ids,
            )
            if validated.context.permission_version == context.permission_version:
                break
            permission_changed = True
            context = validated.context
            if not context.allowed_folder_ids:
                latest_candidates = ()
                validated = _ValidatedCandidates(context=context, chunks=(), rejected_count=0)
                break
            if attempt == 1:
                break

        if validated is None:
            raise RetrievalUnavailableError("Candidate validation did not complete")
        ranked_chunks = await self._rank_authorized_candidates(
            query=normalized_query,
            candidates=validated.chunks,
            limit=limit,
        )

        # A permission change during an external Rerank call must not return stale
        # evidence. The next user request can safely retry with the new scope.
        async with self._database.session() as session:
            final_context = self._restrict_context(
                await build_authorization_context(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    user_id=user_id,
                ),
                routed_folder_ids,
            )
        if final_context.permission_version != validated.context.permission_version:
            permission_changed = True
            ranked_chunks = ()
            validated = _ValidatedCandidates(
                context=final_context,
                chunks=(),
                rejected_count=validated.rejected_count + len(validated.chunks),
            )
        return RetrievalResult(
            knowledge_base_id=knowledge_base_id,
            user_id=user_id,
            query=normalized_query,
            permission_version=validated.context.permission_version,
            allowed_folder_ids=validated.context.allowed_folder_ids,
            chunks=ranked_chunks,
            vector_candidate_count=len(latest_candidates),
            rejected_candidate_count=validated.rejected_count,
            permission_changed_during_query=permission_changed,
            retrieval_mode=self._retrieval_mode,
            rerank_model=self._reranker.model if self._reranker else None,
        )

    @property
    def _retrieval_mode(self) -> str:
        return "hybrid_rrf_rerank" if self._reranker is not None else "hybrid_rrf"

    @staticmethod
    def _restrict_context(
        context: AuthorizationContext,
        routed_folder_ids: Sequence[str] | None,
    ) -> AuthorizationContext:
        if routed_folder_ids is None:
            return context
        requested = set(routed_folder_ids)
        allowed = tuple(
            folder_id
            for folder_id in context.allowed_folder_ids
            if folder_id in requested
        )
        return AuthorizationContext(
            knowledge_base_id=context.knowledge_base_id,
            user_id=context.user_id,
            active_group_ids=context.active_group_ids,
            allowed_folder_ids=allowed,
            permission_version=context.permission_version,
        )

    async def _rank_authorized_candidates(
        self,
        *,
        query: str,
        candidates: tuple[RetrievedChunk, ...],
        limit: int,
    ) -> tuple[RetrievedChunk, ...]:
        if not candidates:
            return ()
        if self._reranker is None:
            return tuple(
                replace(chunk, fusion_score=chunk.score)
                for chunk in candidates[:limit]
            )
        pool = candidates[: self._rerank_max_candidates]
        top_n = min(limit, len(pool))
        rankings = await self._reranker.rerank(
            query=query,
            documents=tuple(chunk.text for chunk in pool),
            top_n=top_n,
        )
        if len(rankings) != top_n:
            raise RetrievalUnavailableError("Rerank provider returned incomplete results")
        return tuple(
            replace(
                pool[result.index],
                score=result.score,
                fusion_score=pool[result.index].score,
                rerank_score=result.score,
            )
            for result in rankings
            if result.score >= self._rerank_min_score
        )

    async def _validate_candidates(
        self,
        *,
        knowledge_base_id: str,
        user_id: str,
        candidates: tuple[VectorSearchResult, ...],
        result_limit: int,
        routed_folder_ids: Sequence[str] | None = None,
    ) -> _ValidatedCandidates:
        parsed: list[tuple[VectorSearchResult, CandidatePayload]] = []
        rejected = 0
        for candidate in candidates:
            try:
                payload = CandidatePayload.model_validate(candidate.payload)
            except ValidationError:
                rejected += 1
                continue
            if (
                payload.knowledge_base_id != knowledge_base_id
                or payload.chunk_id != candidate.id
                or not math.isfinite(candidate.score)
                or hashlib.sha256(payload.text.encode("utf-8")).hexdigest()
                != payload.text_sha256
            ):
                rejected += 1
                continue
            parsed.append((candidate, payload))

        async with self._database.session() as session:
            context = self._restrict_context(
                await build_authorization_context(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    user_id=user_id,
                ),
                routed_folder_ids,
            )
            allowed = set(context.allowed_folder_ids)
            version_ids = tuple({payload.document_version_id for _, payload in parsed})
            if not version_ids or not allowed:
                return _ValidatedCandidates(
                    context=context,
                    chunks=(),
                    rejected_count=rejected + len(parsed),
                )
            rows = (
                await session.execute(
                    select(Document, DocumentVersion)
                    .join(
                        DocumentVersion,
                        and_(
                            DocumentVersion.knowledge_base_id
                            == Document.knowledge_base_id,
                            DocumentVersion.document_id == Document.id,
                            DocumentVersion.id == Document.active_version_id,
                        ),
                    )
                    .where(
                        Document.knowledge_base_id == knowledge_base_id,
                        Document.status == DocumentStatus.ACTIVE.value,
                        Document.folder_id.in_(allowed),
                        DocumentVersion.id.in_(version_ids),
                        DocumentVersion.ingestion_status == IngestionStatus.READY.value,
                        DocumentVersion.indexing_status == IndexingStatus.READY.value,
                    )
                )
            ).all()
        valid_versions = {version.id: (document, version) for document, version in rows}

        chunks: list[RetrievedChunk] = []
        seen_chunk_ids: set[str] = set()
        for candidate, payload in parsed:
            pair = valid_versions.get(payload.document_version_id)
            if pair is None:
                rejected += 1
                continue
            document, version = pair
            if (
                payload.document_id != document.id
                or payload.folder_scope_id != document.folder_id
                or payload.folder_scope_id not in allowed
                or payload.source_sha256 != version.sha256
                or payload.embedding_provider != version.embedding_provider
                or payload.embedding_model != version.embedding_model
                or payload.index_revision != version.index_revision
                or payload.chunk_id in seen_chunk_ids
            ):
                rejected += 1
                continue
            seen_chunk_ids.add(payload.chunk_id)
            chunks.append(
                RetrievedChunk(
                    chunk_id=payload.chunk_id,
                    score=candidate.score,
                    text=payload.text,
                    text_sha256=payload.text_sha256,
                    ordinal=payload.ordinal,
                    heading_path=payload.heading_path,
                    source_refs=tuple(
                        ref.model_dump(mode="json") for ref in payload.source_refs
                    ),
                    knowledge_base_id=knowledge_base_id,
                    folder_scope_id=document.folder_id,
                    document_id=document.id,
                    document_version_id=version.id,
                    document_name=document.name,
                    version_number=version.version_number,
                )
            )
            if len(chunks) >= result_limit:
                break
        return _ValidatedCandidates(
            context=context,
            chunks=tuple(chunks),
            rejected_count=rejected,
        )
