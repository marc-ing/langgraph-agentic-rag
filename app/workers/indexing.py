import argparse
import asyncio
import logging
import os
import socket

from app.core.config import Settings
from app.core.database import Database
from app.core.logging import configure_logging
from app.modules.document.storage import MinioObjectStorage
from app.modules.ingestion.queue import IngestionJobQueue
from app.modules.retrieval.embedding import build_embedding_provider
from app.modules.retrieval.indexing import IndexingConfiguration, IndexingWorker
from app.modules.retrieval.qdrant import build_vector_store
from app.modules.provider_config.runtime import ProviderRuntime


logger = logging.getLogger(__name__)


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the vector indexing worker")
    parser.add_argument(
        "--worker-id",
        default=f"index-{socket.gethostname()}-{os.getpid()}",
        help="Stable identifier used to own job leases",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Process at most one eligible job, then exit",
    )
    return parser.parse_args()


async def _run(arguments: argparse.Namespace) -> None:
    settings = Settings()
    configure_logging(settings.log_level)
    database = Database(settings)
    storage = MinioObjectStorage(settings)
    vector_store = build_vector_store(settings)
    if vector_store is None:
        await database.dispose()
        raise RuntimeError("Qdrant is disabled; set RAG_QDRANT_ENABLED=true")
    provider_runtime = ProviderRuntime(
        database=database,
        settings=settings,
        vector_store=vector_store,
    )
    worker = IndexingWorker(
        queue=IngestionJobQueue(
            database=database,
            lease_seconds=settings.ingestion_worker_lease_seconds,
            retry_base_seconds=settings.ingestion_worker_retry_base_seconds,
        ),
        storage=storage,
        vector_store=vector_store,
        embedding_provider=build_embedding_provider(settings),
        embedding_provider_resolver=provider_runtime.embedding_provider,
        configuration=IndexingConfiguration(
            embedding_batch_size=settings.embedding_batch_size,
            upsert_batch_size=settings.qdrant_upsert_batch_size,
            max_artifact_bytes=settings.chunk_preview_max_bytes,
            sparse_hash_space=settings.sparse_hash_space,
        ),
    )
    try:
        await storage.initialize()
        await vector_store.ping()
        if arguments.once:
            result = await worker.run_once(worker_id=arguments.worker_id)
            logger.info(
                "index worker run completed status=%s job_id=%s detail=%s",
                result.status,
                result.job_id,
                result.detail,
            )
            return
        await worker.run_forever(
            worker_id=arguments.worker_id,
            poll_seconds=settings.ingestion_worker_poll_seconds,
        )
    finally:
        await database.dispose()


def main() -> None:
    try:
        asyncio.run(_run(_arguments()))
    except KeyboardInterrupt:
        logger.info("index worker stopped")


if __name__ == "__main__":
    main()
