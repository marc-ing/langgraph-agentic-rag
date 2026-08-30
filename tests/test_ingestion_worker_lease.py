import asyncio
from datetime import UTC, datetime, timedelta

from app.modules.document.models import IngestionJobType
from app.modules.ingestion.parsers import ParserRegistry
from app.modules.ingestion.queue import (
    ClaimedIngestionJob,
    IngestionJobLeaseLostError,
)
from app.modules.ingestion.worker import IngestionWorker, WorkerRunStatus


class LeaseLostQueue:
    async def claim_next(
        self,
        *,
        worker_id: str,
        allowed_parser_tools,
        allowed_job_types,
    ):
        return ClaimedIngestionJob(
            id="job-1",
            knowledge_base_id="kb-1",
            document_id="document-1",
            document_version_id="version-1",
            folder_scope_id="folder-1",
            job_type=IngestionJobType.DELETE.value,
            attempt_count=2,
            max_attempts=3,
            lease_expires_at=datetime.now(UTC).replace(tzinfo=None)
            + timedelta(minutes=1),
            file_extension="md",
            original_filename="deleted.md",
            content_type="text/markdown",
            size_bytes=1,
            source_sha256="a" * 64,
            storage_bucket="test",
            storage_object_key="raw.md",
            parsed_storage_object_key=None,
            parsed_asset_object_keys=(),
            chunk_storage_object_key=None,
            parser_tool=None,
        )

    async def succeed(self, *, job_id: str, worker_id: str, artifact):
        raise IngestionJobLeaseLostError("lease expired")

    async def fail(self, *, job_id: str, worker_id: str, error: str):
        raise IngestionJobLeaseLostError("lease expired")


class DeleteOnlyStorage:
    bucket = "test"

    def __init__(self) -> None:
        self.removed: list[str] = []

    async def remove_object(self, *, object_key: str) -> None:
        self.removed.append(object_key)


def test_worker_returns_a_failure_result_when_lease_is_lost_during_commit():
    storage = DeleteOnlyStorage()
    worker = IngestionWorker(
        queue=LeaseLostQueue(),
        storage=storage,
        parsers=ParserRegistry([]),
        spool_max_bytes=1024,
    )

    result = asyncio.run(worker.run_once(worker_id="expired-worker"))

    assert result.status is WorkerRunStatus.FAILED
    assert result.job_id == "job-1"
    assert "lease was lost" in (result.detail or "")
    assert storage.removed == ["raw.md"]
