import asyncio
import hashlib
from datetime import UTC, datetime, timedelta

from app.modules.document.models import IngestionJobType
from app.modules.document.storage import DownloadedObject, ObjectStat
from app.modules.ingestion.chunking import ChunkArtifact, ChunkSourceRef, DocumentChunk
from app.modules.ingestion.normalized import BlockType, SourceLocation
from app.modules.ingestion.queue import (
    ClaimedIngestionJob,
    FailedJobResult,
    IndexArtifact,
)
from app.modules.ingestion.worker import WorkerRunStatus
from app.modules.retrieval.embedding import EmbeddingDescriptor
from app.modules.retrieval.indexing import IndexingConfiguration, IndexingWorker


def artifact_bytes() -> bytes:
    text = "项目 A 的交付时间是 2026 年 10 月。"
    digest = hashlib.sha256(text.encode()).hexdigest()
    return ChunkArtifact(
        knowledge_base_id="kb-1",
        document_id="document-1",
        document_version_id="version-1",
        folder_scope_id="folder-allowed",
        source_sha256="a" * 64,
        max_chars=1200,
        overlap_chars=120,
        chunks=(
            DocumentChunk(
                chunk_id="018f5c4e-7200-7000-8000-000000000001",
                ordinal=0,
                text=text,
                text_sha256=digest,
                char_count=len(text),
                heading_path=("项目 A",),
                source_refs=(
                    ChunkSourceRef(
                        block_id="block-1",
                        block_type=BlockType.PARAGRAPH,
                        text_start=0,
                        text_end=len(text),
                        source=SourceLocation(page_number=1),
                    ),
                ),
            ),
        ),
    ).to_json_bytes()


def claimed(content: bytes) -> ClaimedIngestionJob:
    return ClaimedIngestionJob(
        id="job-1",
        knowledge_base_id="kb-1",
        document_id="document-1",
        document_version_id="version-1",
        folder_scope_id="folder-allowed",
        job_type=IngestionJobType.INDEX.value,
        attempt_count=1,
        max_attempts=3,
        lease_expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=1),
        file_extension="md",
        original_filename="project.md",
        content_type="text/markdown",
        size_bytes=10,
        source_sha256="a" * 64,
        storage_bucket="documents",
        storage_object_key="raw.md",
        parsed_storage_object_key="normalized.json",
        parsed_asset_object_keys=(),
        chunk_storage_object_key="chunks.json",
        parser_tool=None,
        chunk_sha256=hashlib.sha256(content).hexdigest(),
        chunk_schema_version=1,
        chunk_count=1,
    )


class FakeQueue:
    def __init__(self, job) -> None:
        self.job = job
        self.succeeded: IndexArtifact | None = None
        self.failed = False

    async def claim_next(self, **kwargs):
        job, self.job = self.job, None
        return job

    async def succeed(self, *, artifact, **kwargs):
        self.succeeded = artifact

    async def fail(self, **kwargs):
        self.failed = True
        return FailedJobResult(
            job_id="job-1",
            will_retry=True,
            attempt_count=1,
            available_at=datetime.now(UTC).replace(tzinfo=None),
        )


class FakeStorage:
    bucket = "documents"

    def __init__(self, content: bytes) -> None:
        self.content = content

    async def stat_object(self, *, object_key: str):
        return ObjectStat("documents", object_key, len(self.content), "application/json", None)

    async def download_object(self, *, object_key: str, destination):
        destination.write(self.content)
        return DownloadedObject("documents", object_key, len(self.content))


class FakeEmbedding:
    descriptor = EmbeddingDescriptor("fake-http", "model-a", 3, "rev-1")

    async def embed_documents(self, texts):
        return tuple((0.1, 0.2, 0.3) for _ in texts)


class FakeVectorStore:
    def __init__(self) -> None:
        self.dimension = None
        self.deleted = []
        self.points = []

    async def ensure_collection(self, *, dimension):
        self.dimension = dimension

    async def delete_document_version(self, **kwargs):
        self.deleted.append(kwargs)

    async def upsert_points(self, points):
        self.points.extend(points)


def test_indexing_worker_indexes_folder_scope_without_acl_principals():
    async def scenario() -> None:
        content = artifact_bytes()
        queue = FakeQueue(claimed(content))
        vector_store = FakeVectorStore()
        worker = IndexingWorker(
            queue=queue,
            storage=FakeStorage(content),
            vector_store=vector_store,
            embedding_provider=FakeEmbedding(),
            configuration=IndexingConfiguration(8, 8, 1024 * 1024),
        )

        result = await worker.run_once(worker_id="index-worker")

        assert result.status is WorkerRunStatus.SUCCEEDED
        assert queue.succeeded == IndexArtifact("fake-http", "model-a", 3, "rev-1", 1)
        assert vector_store.dimension == 3
        assert vector_store.points[0].payload["folder_scope_id"] == "folder-allowed"
        assert vector_store.points[0].sparse_vector.indices
        assert vector_store.points[0].payload["sparse_revision"].startswith(
            "hashed-cjk-bigram-v1-"
        )
        assert "user_ids" not in vector_store.points[0].payload
        assert "group_ids" not in vector_store.points[0].payload

    asyncio.run(scenario())


def test_indexing_worker_fails_closed_on_chunk_digest_mismatch():
    async def scenario() -> None:
        content = artifact_bytes()
        job = claimed(content)
        job = ClaimedIngestionJob(
            **{**job.__dict__, "chunk_sha256": "f" * 64}
        )
        queue = FakeQueue(job)
        worker = IndexingWorker(
            queue=queue,
            storage=FakeStorage(content),
            vector_store=FakeVectorStore(),
            embedding_provider=FakeEmbedding(),
            configuration=IndexingConfiguration(8, 8, 1024 * 1024),
        )

        result = await worker.run_once(worker_id="index-worker")

        assert result.status is WorkerRunStatus.RETRY_SCHEDULED
        assert queue.failed is True

    asyncio.run(scenario())


def test_indexing_worker_resolves_latest_embedding_before_claiming_job():
    async def scenario() -> None:
        content = artifact_bytes()
        queue = FakeQueue(claimed(content))
        calls = 0

        async def resolve_embedding():
            nonlocal calls
            calls += 1
            return FakeEmbedding()

        worker = IndexingWorker(
            queue=queue,
            storage=FakeStorage(content),
            vector_store=FakeVectorStore(),
            embedding_provider=None,
            embedding_provider_resolver=resolve_embedding,
            configuration=IndexingConfiguration(8, 8, 1024 * 1024),
        )

        result = await worker.run_once(worker_id="dynamic-index-worker")

        assert result.status is WorkerRunStatus.SUCCEEDED
        assert calls == 1
        assert queue.succeeded is not None
        assert queue.succeeded.model == "model-a"

    asyncio.run(scenario())
