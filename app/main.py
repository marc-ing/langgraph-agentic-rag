from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.api.v1.router import api_v1_router
from app.core.config import Settings, get_settings
from app.core.database import Database
from app.core.exception_handlers import install_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import install_request_id_middleware
from app.core.metrics import MetricsRegistry
from app.modules.document.storage import MinioObjectStorage, ObjectStorage
from app.modules.document.service import DocumentService
from app.modules.ingestion.queue import IngestionJobQueue
from app.modules.demo.service import DemoService
from app.modules.agent.service import AgenticRagService
from app.modules.retrieval.embedding import EmbeddingProvider, build_embedding_provider
from app.modules.retrieval.llm import LlmProvider, build_llm_provider
from app.modules.retrieval.qdrant import VectorStore, build_vector_store
from app.modules.retrieval.rerank import RerankProvider, build_rerank_provider
from app.modules.retrieval.service import PermissionAwareRetrievalService
from app.modules.retrieval.reconciliation import IndexReconciler
from app.modules.provider_config.runtime import ProviderRuntime


def create_app(
    settings: Settings | None = None,
    database: Database | None = None,
    object_storage: ObjectStorage | None = None,
    vector_store: VectorStore | None = None,
    embedding_provider: EmbeddingProvider | None = None,
    rerank_provider: RerankProvider | None = None,
    llm_provider: LlmProvider | None = None,
) -> FastAPI:
    """Create an application instance with explicit, testable settings."""
    resolved_settings = settings or get_settings()
    resolved_database = database or Database(resolved_settings)
    resolved_object_storage = object_storage or MinioObjectStorage(resolved_settings)
    resolved_vector_store = vector_store or build_vector_store(resolved_settings)
    resolved_embedding_provider = (
        embedding_provider or build_embedding_provider(resolved_settings)
    )
    resolved_rerank_provider = rerank_provider or build_rerank_provider(
        resolved_settings
    )
    resolved_llm_provider = llm_provider or build_llm_provider(resolved_settings)
    provider_runtime = (
        ProviderRuntime(
            database=resolved_database,
            settings=resolved_settings,
            vector_store=resolved_vector_store,
            embedding_override=embedding_provider,
            rerank_override=rerank_provider,
            llm_override=llm_provider,
        )
        if isinstance(resolved_database, Database)
        else None
    )
    configure_logging(resolved_settings.log_level)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await resolved_database.dispose()

    app = FastAPI(
        title=resolved_settings.app_name,
        version=resolved_settings.app_version,
        docs_url="/docs" if resolved_settings.docs_enabled else None,
        redoc_url="/redoc" if resolved_settings.docs_enabled else None,
        openapi_url="/openapi.json" if resolved_settings.docs_enabled else None,
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.state.metrics = MetricsRegistry()
    app.state.database = resolved_database
    app.state.object_storage = resolved_object_storage
    app.state.vector_store = resolved_vector_store
    app.state.embedding_provider = resolved_embedding_provider
    app.state.rerank_provider = resolved_rerank_provider
    app.state.llm_provider = resolved_llm_provider
    app.state.provider_runtime = provider_runtime
    app.state.document_service = DocumentService(
        database=resolved_database,
        storage=resolved_object_storage,
        max_upload_bytes=resolved_settings.document_max_upload_bytes,
        chunk_preview_max_bytes=resolved_settings.chunk_preview_max_bytes,
        vector_store=resolved_vector_store,
    )
    app.state.ingestion_queue = IngestionJobQueue(
        database=resolved_database,
        lease_seconds=resolved_settings.ingestion_worker_lease_seconds,
        retry_base_seconds=resolved_settings.ingestion_worker_retry_base_seconds,
    )
    app.state.index_reconciler = (
        IndexReconciler(
            database=resolved_database,
            vector_store=resolved_vector_store,
        )
        if resolved_vector_store is not None
        else None
    )
    app.state.retrieval_service = (
        PermissionAwareRetrievalService(
            database=resolved_database,
            embedding_provider=resolved_embedding_provider,
            vector_store=resolved_vector_store,
            candidate_multiplier=resolved_settings.retrieval_candidate_multiplier,
            max_candidates=resolved_settings.retrieval_max_candidates,
            rerank_provider=resolved_rerank_provider,
            rerank_max_candidates=resolved_settings.rerank_max_candidates,
            rerank_min_score=resolved_settings.rerank_min_score,
            sparse_hash_space=resolved_settings.sparse_hash_space,
        )
        if resolved_embedding_provider is not None
        and resolved_vector_store is not None
        else None
    )
    app.state.agent_service = (
        AgenticRagService(
            database=resolved_database,
            retrieval_service=app.state.retrieval_service,
            llm_provider=resolved_llm_provider,
            max_steps=resolved_settings.agent_max_steps,
            route_max_scopes=resolved_settings.agent_route_max_scopes,
            max_evidence=resolved_settings.agent_max_evidence,
            sparse_hash_space=resolved_settings.sparse_hash_space,
        )
        if app.state.retrieval_service is not None
        else None
    )
    app.state.demo_service = DemoService(
        database=resolved_database,
        agent_service=app.state.agent_service,
        agent_service_resolver=(
            provider_runtime.agent_service
            if provider_runtime is not None
            else None
        ),
        session_ttl_seconds=resolved_settings.demo_session_ttl_seconds,
        citation_ttl_seconds=resolved_settings.citation_ttl_seconds,
    )

    install_request_id_middleware(app)
    install_exception_handlers(app)
    app.include_router(api_v1_router, prefix=resolved_settings.api_v1_prefix)

    web_root = Path(__file__).parent / "web"
    app.mount("/static", StaticFiles(directory=web_root / "static"), name="static")

    @app.get("/", include_in_schema=False)
    async def root() -> RedirectResponse:
        return RedirectResponse(url="/admin", status_code=307)

    @app.get("/admin", include_in_schema=False)
    async def admin_console() -> FileResponse:
        return FileResponse(web_root / "admin.html")

    @app.get("/demo", include_in_schema=False)
    async def demo_console() -> FileResponse:
        return FileResponse(web_root / "demo.html")

    return app


app = create_app()
