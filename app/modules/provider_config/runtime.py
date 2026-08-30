from dataclasses import dataclass

from app.core.config import Settings
from app.core.database import Database
from app.modules.agent.service import AgenticRagService
from app.modules.provider_config.service import (
    ResolvedProviderSettings,
    cipher_from_settings,
    load_provider_settings,
)
from app.modules.retrieval.embedding import (
    EmbeddingProvider,
    HttpEmbeddingProvider,
)
from app.modules.retrieval.llm import HttpLlmProvider, LlmProvider
from app.modules.retrieval.qdrant import VectorStore
from app.modules.retrieval.rerank import HttpRerankProvider, RerankProvider
from app.modules.retrieval.service import PermissionAwareRetrievalService


@dataclass(frozen=True)
class RuntimeProviders:
    settings: ResolvedProviderSettings
    embedding: EmbeddingProvider | None
    rerank: RerankProvider | None
    llm: LlmProvider | None


class ProviderRuntime:
    """Resolve the latest database configuration at each operation boundary."""

    def __init__(
        self,
        *,
        database: Database,
        settings: Settings,
        vector_store: VectorStore | None,
        embedding_override: EmbeddingProvider | None = None,
        rerank_override: RerankProvider | None = None,
        llm_override: LlmProvider | None = None,
    ) -> None:
        self._database = database
        self._settings = settings
        self._vector_store = vector_store
        self._cipher = cipher_from_settings(settings)
        self._embedding_override = embedding_override
        self._rerank_override = rerank_override
        self._llm_override = llm_override

    async def settings(self) -> ResolvedProviderSettings:
        async with self._database.session() as session:
            return await load_provider_settings(
                session,
                settings=self._settings,
                cipher=self._cipher,
            )

    async def providers(self) -> RuntimeProviders:
        resolved = await self.settings()
        embedding = self._embedding_override
        if embedding is None and resolved.embedding.provider == "http":
            embedding = HttpEmbeddingProvider(
                endpoint=resolved.embedding.endpoint,
                api_key=resolved.embedding.api_key,
                model=resolved.embedding.model,
                dimension=resolved.embedding.dimension,
                revision=resolved.embedding.revision,
                timeout_seconds=resolved.embedding.timeout_seconds,
            )
        rerank = self._rerank_override
        if rerank is None and resolved.rerank.provider == "http":
            rerank = HttpRerankProvider(
                endpoint=resolved.rerank.endpoint,
                api_key=resolved.rerank.api_key,
                model=resolved.rerank.model,
                timeout_seconds=resolved.rerank.timeout_seconds,
            )
        llm = self._llm_override
        if llm is None and resolved.llm.provider == "http":
            llm = HttpLlmProvider(
                endpoint=resolved.llm.endpoint,
                api_key=resolved.llm.api_key,
                model=resolved.llm.model,
                timeout_seconds=resolved.llm.timeout_seconds,
                max_output_tokens=resolved.llm.max_output_tokens,
                temperature=resolved.llm.temperature,
            )
        return RuntimeProviders(resolved, embedding, rerank, llm)

    async def embedding_provider(self) -> EmbeddingProvider | None:
        return (await self.providers()).embedding

    async def retrieval_service(self) -> PermissionAwareRetrievalService | None:
        providers = await self.providers()
        if providers.embedding is None or self._vector_store is None:
            return None
        return PermissionAwareRetrievalService(
            database=self._database,
            embedding_provider=providers.embedding,
            vector_store=self._vector_store,
            candidate_multiplier=self._settings.retrieval_candidate_multiplier,
            max_candidates=self._settings.retrieval_max_candidates,
            rerank_provider=providers.rerank,
            rerank_max_candidates=providers.settings.rerank.max_candidates,
            rerank_min_score=self._settings.rerank_min_score,
            sparse_hash_space=self._settings.sparse_hash_space,
        )

    async def agent_service(self) -> AgenticRagService | None:
        providers = await self.providers()
        if providers.embedding is None or self._vector_store is None:
            return None
        retrieval = PermissionAwareRetrievalService(
            database=self._database,
            embedding_provider=providers.embedding,
            vector_store=self._vector_store,
            candidate_multiplier=self._settings.retrieval_candidate_multiplier,
            max_candidates=self._settings.retrieval_max_candidates,
            rerank_provider=providers.rerank,
            rerank_max_candidates=providers.settings.rerank.max_candidates,
            rerank_min_score=self._settings.rerank_min_score,
            sparse_hash_space=self._settings.sparse_hash_space,
        )
        return AgenticRagService(
            database=self._database,
            retrieval_service=retrieval,
            llm_provider=providers.llm,
            max_steps=self._settings.agent_max_steps,
            route_max_scopes=self._settings.agent_route_max_scopes,
            max_evidence=self._settings.agent_max_evidence,
            sparse_hash_space=self._settings.sparse_hash_space,
        )
