import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from io import BytesIO

from app.modules.document.models import IngestionJobType
from app.modules.document.storage import ObjectStorage
from app.modules.ingestion.chunking import ChunkArtifact
from app.modules.ingestion.queue import (
    ClaimedIngestionJob,
    IndexArtifact,
    IngestionJobLeaseLostError,
    IngestionJobQueue,
)
from app.modules.ingestion.worker import WorkerRunResult, WorkerRunStatus
from app.modules.retrieval.embedding import EmbeddingProvider
from app.modules.retrieval.qdrant import VectorPoint, VectorStore
from app.modules.retrieval.sparse import HashedSparseEncoder


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class IndexingConfiguration:
    embedding_batch_size: int
    upsert_batch_size: int
    max_artifact_bytes: int
    sparse_hash_space: int = 1_048_576

    def __post_init__(self) -> None:
        if (
            self.embedding_batch_size <= 0
            or self.upsert_batch_size <= 0
            or self.max_artifact_bytes <= 0
            or self.sparse_hash_space < 65_536
        ):
            raise ValueError("Indexing batch and artifact limits must be positive")


class IndexingWorker:
    def __init__(
        self,
        *,
        queue: IngestionJobQueue,
        storage: ObjectStorage,
        vector_store: VectorStore,
        embedding_provider: EmbeddingProvider | None,
        embedding_provider_resolver: Callable[
            [], Awaitable[EmbeddingProvider | None]
        ] | None = None,
        configuration: IndexingConfiguration,
    ) -> None:
        self._queue = queue
        self._storage = storage
        self._vector_store = vector_store
        self._embedding = embedding_provider
        self._embedding_resolver = embedding_provider_resolver
        self._configuration = configuration
        self._sparse_encoder = HashedSparseEncoder(
            hash_space=configuration.sparse_hash_space
        )

    async def run_once(self, *, worker_id: str) -> WorkerRunResult:
        embedding = (
            await self._embedding_resolver()
            if self._embedding_resolver is not None
            else self._embedding
        )
        allowed_types = {IngestionJobType.DELETE_INDEX}
        if embedding is not None:
            allowed_types.add(IngestionJobType.INDEX)
        claimed = await self._queue.claim_next(
            worker_id=worker_id,
            allowed_job_types=frozenset(allowed_types),
        )
        if claimed is None:
            return WorkerRunResult(WorkerRunStatus.IDLE)

        artifact: IndexArtifact | None = None
        try:
            if claimed.job_type == IngestionJobType.DELETE_INDEX.value:
                await self._vector_store.delete_document_version(
                    knowledge_base_id=claimed.knowledge_base_id,
                    document_id=claimed.document_id,
                    document_version_id=claimed.document_version_id,
                )
            elif claimed.job_type == IngestionJobType.INDEX.value:
                artifact = await self._index_document(claimed, embedding)
            else:
                raise RuntimeError("Index worker claimed an unsupported job type")
            await self._queue.succeed(
                job_id=claimed.id,
                worker_id=worker_id,
                artifact=artifact,
            )
        except Exception as exc:
            try:
                failed = await self._queue.fail(
                    job_id=claimed.id,
                    worker_id=worker_id,
                    error=str(exc),
                )
            except IngestionJobLeaseLostError:
                detail = f"{exc}; worker lease was lost before failure recording"
                logger.warning(
                    "index job lease lost job_id=%s error=%s",
                    claimed.id,
                    exc,
                )
                return WorkerRunResult(WorkerRunStatus.FAILED, claimed.id, detail)
            status = (
                WorkerRunStatus.RETRY_SCHEDULED
                if failed.will_retry
                else WorkerRunStatus.FAILED
            )
            logger.warning(
                "index job failed job_id=%s attempt=%s retry=%s error=%s",
                claimed.id,
                failed.attempt_count,
                failed.will_retry,
                exc,
            )
            return WorkerRunResult(status, claimed.id, str(exc))

        logger.info(
            "index job succeeded job_id=%s type=%s points=%s",
            claimed.id,
            claimed.job_type,
            artifact.point_count if artifact is not None else 0,
        )
        return WorkerRunResult(WorkerRunStatus.SUCCEEDED, claimed.id)

    async def run_forever(
        self,
        *,
        worker_id: str,
        poll_seconds: float,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        if poll_seconds <= 0:
            raise ValueError("Worker poll interval must be positive")
        stop = stop_event or asyncio.Event()
        while not stop.is_set():
            result = await self.run_once(worker_id=worker_id)
            if result.status is not WorkerRunStatus.IDLE:
                continue
            try:
                await asyncio.wait_for(stop.wait(), timeout=poll_seconds)
            except TimeoutError:
                pass

    async def _index_document(
        self,
        claimed: ClaimedIngestionJob,
        embedding: EmbeddingProvider | None,
    ) -> IndexArtifact:
        if embedding is None:
            raise RuntimeError("Embedding provider is disabled")
        chunk_artifact = await self._load_chunk_artifact(claimed)
        descriptor = embedding.descriptor
        await self._vector_store.ensure_collection(dimension=descriptor.dimension)

        # A retry replaces a partial prior attempt for this immutable version.
        await self._vector_store.delete_document_version(
            knowledge_base_id=claimed.knowledge_base_id,
            document_id=claimed.document_id,
            document_version_id=claimed.document_version_id,
        )
        points: list[VectorPoint] = []
        chunks = chunk_artifact.chunks
        for offset in range(0, len(chunks), self._configuration.embedding_batch_size):
            batch = chunks[offset : offset + self._configuration.embedding_batch_size]
            vectors = await embedding.embed_documents(
                tuple(chunk.text for chunk in batch)
            )
            if len(vectors) != len(batch):
                raise RuntimeError("Embedding provider returned the wrong vector count")
            for chunk, vector in zip(batch, vectors, strict=True):
                points.append(
                    VectorPoint(
                        id=chunk.chunk_id,
                        vector=vector,
                        sparse_vector=self._sparse_encoder.encode(chunk.text),
                        payload={
                            "knowledge_base_id": chunk_artifact.knowledge_base_id,
                            "document_id": chunk_artifact.document_id,
                            "document_version_id": chunk_artifact.document_version_id,
                            "folder_scope_id": chunk_artifact.folder_scope_id,
                            "chunk_id": chunk.chunk_id,
                            "ordinal": chunk.ordinal,
                            "text": chunk.text,
                            "text_sha256": chunk.text_sha256,
                            "heading_path": list(chunk.heading_path),
                            "source_refs": [
                                ref.model_dump(mode="json") for ref in chunk.source_refs
                            ],
                            "source_sha256": chunk_artifact.source_sha256,
                            "embedding_provider": descriptor.provider,
                            "embedding_model": descriptor.model,
                            "index_revision": descriptor.revision,
                            "sparse_revision": self._sparse_encoder.revision,
                        },
                    )
                )
                if len(points) >= self._configuration.upsert_batch_size:
                    await self._vector_store.upsert_points(tuple(points))
                    points.clear()
        if points:
            await self._vector_store.upsert_points(tuple(points))

        return IndexArtifact(
            provider=descriptor.provider,
            model=descriptor.model,
            dimension=descriptor.dimension,
            revision=descriptor.revision,
            point_count=chunk_artifact.chunk_count,
        )

    async def _load_chunk_artifact(
        self,
        claimed: ClaimedIngestionJob,
    ) -> ChunkArtifact:
        if (
            claimed.chunk_storage_object_key is None
            or claimed.chunk_sha256 is None
            or claimed.chunk_schema_version is None
        ):
            raise RuntimeError("Chunk artifact metadata is incomplete")
        stat = await self._storage.stat_object(
            object_key=claimed.chunk_storage_object_key
        )
        if stat.size > self._configuration.max_artifact_bytes:
            raise RuntimeError("Chunk artifact exceeds the indexing size limit")
        destination = BytesIO()
        downloaded = await self._storage.download_object(
            object_key=claimed.chunk_storage_object_key,
            destination=destination,
        )
        content = destination.getvalue()
        if downloaded.size != stat.size or len(content) != stat.size:
            raise RuntimeError("Chunk artifact size mismatch")
        if hashlib.sha256(content).hexdigest() != claimed.chunk_sha256:
            raise RuntimeError("Chunk artifact digest mismatch")
        try:
            artifact = ChunkArtifact.model_validate_json(content)
        except ValueError as exc:
            raise RuntimeError("Chunk artifact JSON is invalid") from exc
        if (
            artifact.schema_version != claimed.chunk_schema_version
            or artifact.knowledge_base_id != claimed.knowledge_base_id
            or artifact.document_id != claimed.document_id
            or artifact.document_version_id != claimed.document_version_id
            or artifact.folder_scope_id != claimed.folder_scope_id
            or artifact.source_sha256 != claimed.source_sha256
            or artifact.chunk_count != claimed.chunk_count
        ):
            raise RuntimeError("Chunk artifact scope or metadata is invalid")
        return artifact
