import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.core.database import Database
from app.core.models import new_uuid
from app.modules.document.models import (
    Document,
    DocumentVersion,
    IngestionJob,
    IngestionJobStatus,
    IngestionJobType,
    IngestionStatus,
)
from app.modules.ingestion.queue import (
    IngestionJobLeaseLostError,
    IngestionJobQueue,
    NormalizedArtifact,
)
from app.modules.ingestion.routing import ParserTool
from app.modules.knowledge.models import KnowledgeBase
from app.modules.knowledge.service import (
    create_folder,
    create_knowledge_base,
    delete_knowledge_base,
)


pytestmark = pytest.mark.integration


def require_database() -> None:
    if os.getenv("RAG_RUN_DB_TESTS") != "1":
        pytest.skip("set RAG_RUN_DB_TESTS=1 to run MySQL integration tests")


class FakeClock:
    def __init__(self) -> None:
        self.current = datetime.now(UTC).replace(
            tzinfo=None,
            microsecond=0,
        ) + timedelta(seconds=1)

    def __call__(self) -> datetime:
        return self.current

    def advance(self, *, seconds: int) -> None:
        self.current += timedelta(seconds=seconds)


async def create_jobs(
    database: Database,
    *,
    count: int = 1,
    max_attempts: int = 3,
) -> tuple[str, list[str]]:
    marker = str(uuid4())
    async with database.session() as session:
        creation = await create_knowledge_base(session, name=f"Worker {marker}")
        child = await create_folder(
            session,
            knowledge_base_id=creation.knowledge_base.id,
            parent_id=creation.root_folder.id,
            name="Worker documents",
        )
        job_ids: list[str] = []
        for number in range(count):
            document_id = new_uuid()
            version_id = new_uuid()
            job_id = new_uuid()
            session.add(
                Document(
                    id=document_id,
                    knowledge_base_id=creation.knowledge_base.id,
                    folder_id=child.folder.id,
                    name=f"worker-{number}.md",
                    current_version_number=1,
                )
            )
            await session.flush()
            session.add(
                DocumentVersion(
                    id=version_id,
                    knowledge_base_id=creation.knowledge_base.id,
                    document_id=document_id,
                    version_number=1,
                    original_filename=f"worker-{number}.md",
                    file_extension="md",
                    content_type="text/markdown",
                    size_bytes=10,
                    sha256=f"{number:064x}",
                    storage_bucket="test-documents",
                    storage_object_key=f"{document_id}/{version_id}.md",
                    created_by="integration-test",
                )
            )
            await session.flush()
            session.add(
                IngestionJob(
                    id=job_id,
                    knowledge_base_id=creation.knowledge_base.id,
                    document_id=document_id,
                    document_version_id=version_id,
                    job_type=IngestionJobType.INGEST.value,
                    max_attempts=max_attempts,
                )
            )
            job_ids.append(job_id)
        return creation.knowledge_base.id, job_ids


async def cleanup(database: Database, knowledge_base_id: str) -> None:
    async with database.session() as session:
        knowledge_base = await session.get(KnowledgeBase, knowledge_base_id)
        if knowledge_base is not None:
            await delete_knowledge_base(session, knowledge_base_id=knowledge_base_id)


def queue(database: Database, clock: FakeClock) -> IngestionJobQueue:
    return IngestionJobQueue(
        database=database,
        lease_seconds=10,
        retry_base_seconds=5,
        clock=clock,
    )


def artifact(job_id: str) -> NormalizedArtifact:
    return NormalizedArtifact(
        parser_tool=ParserTool.MARKDOWN,
        schema_version=1,
        storage_bucket="test-documents",
        storage_object_key=f"normalized/{job_id}.json",
        sha256="f" * 64,
        chunk_schema_version=1,
        chunk_storage_bucket="test-documents",
        chunk_storage_object_key=f"chunks/{job_id}.json",
        chunk_sha256="e" * 64,
        chunk_count=2,
    )


def test_claim_and_success_update_job_and_document_version_atomically():
    require_database()

    async def scenario() -> None:
        database = Database(Settings())
        clock = FakeClock()
        knowledge_base_id, job_ids = await create_jobs(database)
        job_queue = queue(database, clock)
        try:
            claimed = await job_queue.claim_next(worker_id="worker-a")
            assert claimed is not None
            assert claimed.id == job_ids[0]
            assert claimed.attempt_count == 1
            assert claimed.parser_tool is ParserTool.MARKDOWN
            assert claimed.lease_expires_at == clock.current + timedelta(seconds=10)

            clock.advance(seconds=3)
            renewed = await job_queue.renew_lease(
                job_id=claimed.id,
                worker_id="worker-a",
            )
            assert renewed == clock.current + timedelta(seconds=10)

            with pytest.raises(IngestionJobLeaseLostError):
                await job_queue.succeed(
                    job_id=claimed.id,
                    worker_id="worker-b",
                    artifact=artifact(claimed.id),
                )

            await job_queue.succeed(
                job_id=claimed.id,
                worker_id="worker-a",
                artifact=artifact(claimed.id),
            )
            async with database.session() as session:
                job = await session.get(IngestionJob, claimed.id)
                version = await session.get(DocumentVersion, claimed.document_version_id)
                assert job is not None
                assert version is not None
                assert job.status == IngestionJobStatus.SUCCEEDED.value
                assert job.claimed_by is None
                assert job.lease_expires_at is None
                assert version.ingestion_status == IngestionStatus.READY.value
                assert version.pending_ocr_count == 0
                assert version.chunk_schema_version == 1
                assert version.chunk_storage_object_key == f"chunks/{claimed.id}.json"
                assert version.chunk_sha256 == "e" * 64
                assert version.chunk_count == 2
                assert version.chunked_at is not None
                index_job = await session.scalar(
                    select(IngestionJob).where(
                        IngestionJob.document_version_id == claimed.document_version_id,
                        IngestionJob.job_type == IngestionJobType.INDEX.value,
                    )
                )
                assert index_job is not None
                assert index_job.status == IngestionJobStatus.PENDING.value
        finally:
            await cleanup(database, knowledge_base_id)
            await database.dispose()

    asyncio.run(scenario())


def test_failures_use_exponential_backoff_and_stop_at_max_attempts():
    require_database()

    async def scenario() -> None:
        database = Database(Settings())
        clock = FakeClock()
        knowledge_base_id, _ = await create_jobs(database, max_attempts=2)
        job_queue = queue(database, clock)
        try:
            first = await job_queue.claim_next(worker_id="worker-a")
            assert first is not None
            failed = await job_queue.fail(
                job_id=first.id,
                worker_id="worker-a",
                error="temporary parser failure",
            )
            assert failed.will_retry is True
            assert failed.available_at == clock.current + timedelta(seconds=5)
            assert await job_queue.claim_next(worker_id="worker-b") is None

            clock.advance(seconds=5)
            second = await job_queue.claim_next(worker_id="worker-b")
            assert second is not None
            assert second.id == first.id
            assert second.attempt_count == 2
            terminal = await job_queue.fail(
                job_id=second.id,
                worker_id="worker-b",
                error="permanent parser failure",
            )
            assert terminal.will_retry is False

            clock.advance(seconds=60)
            assert await job_queue.claim_next(worker_id="worker-c") is None
            async with database.session() as session:
                version = await session.get(DocumentVersion, second.document_version_id)
                assert version is not None
                assert version.ingestion_status == IngestionStatus.FAILED.value
                assert version.error_message == "permanent parser failure"
        finally:
            await cleanup(database, knowledge_base_id)
            await database.dispose()

    asyncio.run(scenario())


def test_expired_lease_is_reclaimed_and_old_owner_cannot_finish():
    require_database()

    async def scenario() -> None:
        database = Database(Settings())
        clock = FakeClock()
        knowledge_base_id, _ = await create_jobs(database)
        job_queue = queue(database, clock)
        try:
            first = await job_queue.claim_next(worker_id="worker-a")
            assert first is not None
            clock.advance(seconds=11)
            with pytest.raises(IngestionJobLeaseLostError):
                await job_queue.renew_lease(job_id=first.id, worker_id="worker-a")
            with pytest.raises(IngestionJobLeaseLostError):
                await job_queue.succeed(
                    job_id=first.id,
                    worker_id="worker-a",
                    artifact=artifact(first.id),
                )

            reclaimed = await job_queue.claim_next(worker_id="worker-b")
            assert reclaimed is not None
            assert reclaimed.id == first.id
            assert reclaimed.attempt_count == 2

            with pytest.raises(IngestionJobLeaseLostError):
                await job_queue.succeed(
                    job_id=first.id,
                    worker_id="worker-a",
                    artifact=artifact(first.id),
                )
            await job_queue.succeed(
                job_id=reclaimed.id,
                worker_id="worker-b",
                artifact=artifact(reclaimed.id),
            )
        finally:
            await cleanup(database, knowledge_base_id)
            await database.dispose()

    asyncio.run(scenario())


def test_manual_retry_resets_terminal_job_attempts():
    require_database()

    async def scenario() -> None:
        database = Database(Settings())
        clock = FakeClock()
        knowledge_base_id, _ = await create_jobs(database, max_attempts=1)
        job_queue = queue(database, clock)
        try:
            claimed = await job_queue.claim_next(worker_id="worker-a")
            assert claimed is not None
            failed = await job_queue.fail(
                job_id=claimed.id,
                worker_id="worker-a",
                error="terminal failure",
            )
            assert failed.will_retry is False
            retried = await job_queue.retry(job_id=claimed.id)
            assert retried.status == IngestionJobStatus.PENDING.value
            assert retried.attempt_count == 0
            claimed_again = await job_queue.claim_next(worker_id="worker-b")
            assert claimed_again is not None
            assert claimed_again.id == claimed.id
            assert claimed_again.attempt_count == 1
        finally:
            await cleanup(database, knowledge_base_id)
            await database.dispose()

    asyncio.run(scenario())


def test_scheduler_maintenance_recovers_expired_lease_fail_closed():
    require_database()

    async def scenario() -> None:
        database = Database(Settings())
        clock = FakeClock()
        knowledge_base_id, _ = await create_jobs(database, max_attempts=2)
        job_queue = queue(database, clock)
        try:
            claimed = await job_queue.claim_next(worker_id="crashed-worker")
            assert claimed is not None
            clock.advance(seconds=11)
            result = await job_queue.maintain_expired_leases()
            assert result.recovered_count == 1
            assert result.terminal_count == 0
            async with database.session() as session:
                job = await session.get(IngestionJob, claimed.id)
                version = await session.get(
                    DocumentVersion,
                    claimed.document_version_id,
                )
                assert job is not None and version is not None
                assert job.status == IngestionJobStatus.FAILED.value
                assert job.claimed_by is None
                assert version.ingestion_status == IngestionStatus.PENDING.value
            reclaimed = await job_queue.claim_next(worker_id="replacement-worker")
            assert reclaimed is not None
            assert reclaimed.id == claimed.id
            assert reclaimed.attempt_count == 2
        finally:
            await cleanup(database, knowledge_base_id)
            await database.dispose()

    asyncio.run(scenario())


def test_concurrent_workers_cannot_claim_the_same_job():
    require_database()

    async def scenario() -> None:
        database = Database(Settings())
        clock = FakeClock()
        knowledge_base_id, job_ids = await create_jobs(database)
        try:
            first_queue = queue(database, clock)
            second_queue = queue(database, clock)
            claims = await asyncio.gather(
                first_queue.claim_next(worker_id="worker-a"),
                second_queue.claim_next(worker_id="worker-b"),
            )
            claimed = [item for item in claims if item is not None]
            assert len(claimed) == 1
            assert claimed[0].id == job_ids[0]

            async with database.session() as session:
                jobs = list(
                    (
                        await session.scalars(
                            select(IngestionJob).where(IngestionJob.id.in_(job_ids))
                        )
                    ).all()
                )
                assert sum(
                    job.status == IngestionJobStatus.RUNNING.value for job in jobs
                ) == 1
        finally:
            await cleanup(database, knowledge_base_id)
            await database.dispose()

    asyncio.run(scenario())
