from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, or_, select

from app.core.database import Database
from app.core.errors import DomainError
from app.modules.document.models import (
    Document,
    DocumentVersion,
    IngestionJob,
    IngestionJobStatus,
    IngestionJobType,
    IngestionStatus,
    IndexingStatus,
)
from app.modules.ingestion.routing import (
    ParserTool,
    extensions_for_parser_tools,
    route_parser_tool,
)
from app.modules.permission.versioning import bump_knowledge_versions


def _utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class IngestionJobLeaseLostError(RuntimeError):
    """Raised when a worker no longer owns the active lease for a job."""


class IngestionJobNotFoundError(DomainError):
    code = "INGESTION_JOB_NOT_FOUND"


class IngestionJobRetryNotAllowedError(DomainError):
    code = "INGESTION_JOB_RETRY_NOT_ALLOWED"


@dataclass(frozen=True)
class ClaimedIngestionJob:
    id: str
    knowledge_base_id: str
    document_id: str
    document_version_id: str
    folder_scope_id: str
    job_type: str
    attempt_count: int
    max_attempts: int
    lease_expires_at: datetime
    file_extension: str | None
    original_filename: str
    content_type: str
    size_bytes: int
    source_sha256: str
    storage_bucket: str
    storage_object_key: str
    parsed_storage_object_key: str | None
    parsed_asset_object_keys: tuple[str, ...]
    chunk_storage_object_key: str | None
    parser_tool: ParserTool | None
    chunk_sha256: str | None = None
    chunk_schema_version: int | None = None
    chunk_count: int = 0


@dataclass(frozen=True)
class FailedJobResult:
    job_id: str
    will_retry: bool
    attempt_count: int
    available_at: datetime


@dataclass(frozen=True)
class QueueMaintenanceResult:
    recovered_count: int
    terminal_count: int


@dataclass(frozen=True)
class NormalizedArtifact:
    parser_tool: ParserTool
    schema_version: int
    storage_bucket: str
    storage_object_key: str
    sha256: str
    chunk_schema_version: int
    chunk_storage_bucket: str
    chunk_storage_object_key: str
    chunk_sha256: str
    chunk_count: int
    asset_object_keys: tuple[str, ...] = ()
    pending_ocr_count: int = 0
    completed_ocr_count: int = 0
    ocr_provider: str | None = None

    @property
    def object_keys(self) -> tuple[str, ...]:
        return (
            *self.asset_object_keys,
            self.storage_object_key,
            self.chunk_storage_object_key,
        )


@dataclass(frozen=True)
class IndexArtifact:
    provider: str
    model: str
    dimension: int
    revision: str
    point_count: int

    def __post_init__(self) -> None:
        if not self.provider.strip() or not self.model.strip() or not self.revision.strip():
            raise ValueError("Index provider, model, and revision are required")
        if self.dimension <= 0 or self.point_count < 0:
            raise ValueError("Index dimension and point count are invalid")


class IngestionJobQueue:
    """MySQL-backed job leasing with short row-locking transactions."""

    def __init__(
        self,
        *,
        database: Database,
        lease_seconds: int,
        retry_base_seconds: int,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        if lease_seconds <= 0 or retry_base_seconds <= 0:
            raise ValueError("Worker lease and retry durations must be positive")
        self._database = database
        self._lease_duration = timedelta(seconds=lease_seconds)
        self._retry_base_seconds = retry_base_seconds
        self._clock = clock

    @staticmethod
    def _worker_id(value: str) -> str:
        normalized = value.strip()
        if not normalized or len(normalized) > 100:
            raise ValueError("Worker ID must contain between 1 and 100 characters")
        return normalized

    async def claim_next(
        self,
        *,
        worker_id: str,
        allowed_parser_tools: frozenset[ParserTool] | None = None,
        allowed_job_types: frozenset[IngestionJobType] | None = None,
    ) -> ClaimedIngestionJob | None:
        owner = self._worker_id(worker_id)
        now = self._clock()
        async with self._database.session() as session:
            statement = (
                select(IngestionJob)
                .join(
                    DocumentVersion,
                    DocumentVersion.id == IngestionJob.document_version_id,
                )
                .join(
                    Document,
                    and_(
                        Document.knowledge_base_id == IngestionJob.knowledge_base_id,
                        Document.id == IngestionJob.document_id,
                    ),
                )
                .where(
                    or_(
                        and_(
                            IngestionJob.status.in_(
                                [
                                    IngestionJobStatus.PENDING.value,
                                    IngestionJobStatus.FAILED.value,
                                ]
                            ),
                            IngestionJob.available_at <= now,
                            IngestionJob.attempt_count < IngestionJob.max_attempts,
                        ),
                        and_(
                            IngestionJob.status == IngestionJobStatus.RUNNING.value,
                            IngestionJob.lease_expires_at.is_not(None),
                            IngestionJob.lease_expires_at <= now,
                        ),
                    )
                )
                .order_by(
                    IngestionJob.available_at,
                    IngestionJob.created_at,
                    IngestionJob.id,
                )
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if allowed_job_types is not None:
                statement = statement.where(
                    IngestionJob.job_type.in_(
                        tuple(job_type.value for job_type in allowed_job_types)
                    )
                )
            if allowed_parser_tools is not None:
                allowed_extensions = extensions_for_parser_tools(
                    allowed_parser_tools
                )
                statement = statement.where(
                    or_(
                        IngestionJob.job_type != IngestionJobType.INGEST.value,
                        and_(
                            IngestionJob.job_type == IngestionJobType.INGEST.value,
                            DocumentVersion.file_extension.in_(allowed_extensions),
                        ),
                    )
                )
            job = await session.scalar(statement)
            if job is None:
                return None

            version = await session.get(DocumentVersion, job.document_version_id)
            document = await session.get(Document, job.document_id)
            if version is None or document is None:
                job.status = IngestionJobStatus.CANCELLED.value
                job.finished_at = now
                job.claimed_by = None
                job.lease_expires_at = None
                job.last_error = "Document version no longer exists"
                job.row_version += 1
                return None

            if job.attempt_count >= job.max_attempts:
                job.status = IngestionJobStatus.FAILED.value
                job.finished_at = now
                job.claimed_by = None
                job.lease_expires_at = None
                job.last_error = job.last_error or "Worker lease expired after final attempt"
                job.row_version += 1
                if job.job_type == IngestionJobType.INGEST.value:
                    version.ingestion_status = IngestionStatus.FAILED.value
                    version.error_message = job.last_error
                    version.row_version += 1
                elif job.job_type == IngestionJobType.INDEX.value:
                    version.indexing_status = IndexingStatus.FAILED.value
                    version.index_error_message = job.last_error
                    version.row_version += 1
                return None

            if (
                job.job_type in {
                    IngestionJobType.INGEST.value,
                    IngestionJobType.INDEX.value,
                }
                and (
                    version.ingestion_status == IngestionStatus.DELETED.value
                    or version.indexing_status == IndexingStatus.DELETED.value
                )
            ):
                job.status = IngestionJobStatus.CANCELLED.value
                job.finished_at = now
                job.claimed_by = None
                job.lease_expires_at = None
                job.last_error = None
                job.row_version += 1
                return None

            lease_expires_at = now + self._lease_duration
            job.status = IngestionJobStatus.RUNNING.value
            job.attempt_count += 1
            job.started_at = now
            job.finished_at = None
            job.claimed_by = owner
            job.lease_expires_at = lease_expires_at
            job.row_version += 1

            parser_tool = None
            if job.job_type == IngestionJobType.INGEST.value:
                version.ingestion_status = IngestionStatus.PROCESSING.value
                version.error_message = None
                version.row_version += 1
                parser_tool = route_parser_tool(version.file_extension)
            elif job.job_type == IngestionJobType.INDEX.value:
                if (
                    version.ingestion_status != IngestionStatus.READY.value
                    or version.chunk_storage_object_key is None
                    or version.chunk_sha256 is None
                ):
                    job.status = IngestionJobStatus.CANCELLED.value
                    job.finished_at = now
                    job.claimed_by = None
                    job.lease_expires_at = None
                    job.last_error = "Chunk artifact is not ready"
                    job.row_version += 1
                    version.indexing_status = IndexingStatus.FAILED.value
                    version.index_error_message = job.last_error
                    version.row_version += 1
                    return None
                version.indexing_status = IndexingStatus.PROCESSING.value
                version.index_error_message = None
                version.row_version += 1

            return ClaimedIngestionJob(
                id=job.id,
                knowledge_base_id=job.knowledge_base_id,
                document_id=job.document_id,
                document_version_id=job.document_version_id,
                folder_scope_id=document.folder_id,
                job_type=job.job_type,
                attempt_count=job.attempt_count,
                max_attempts=job.max_attempts,
                lease_expires_at=lease_expires_at,
                file_extension=version.file_extension,
                original_filename=version.original_filename,
                content_type=version.content_type,
                size_bytes=version.size_bytes,
                source_sha256=version.sha256,
                storage_bucket=version.storage_bucket,
                storage_object_key=version.storage_object_key,
                parsed_storage_object_key=version.parsed_storage_object_key,
                parsed_asset_object_keys=tuple(
                    version.parsed_asset_manifest or ()
                ),
                chunk_storage_object_key=version.chunk_storage_object_key,
                parser_tool=parser_tool,
                chunk_sha256=version.chunk_sha256,
                chunk_schema_version=version.chunk_schema_version,
                chunk_count=version.chunk_count,
            )

    async def renew_lease(self, *, job_id: str, worker_id: str) -> datetime:
        owner = self._worker_id(worker_id)
        now = self._clock()
        async with self._database.session() as session:
            job = await self._owned_running_job(
                session,
                job_id=job_id,
                owner=owner,
                now=now,
            )
            job.lease_expires_at = now + self._lease_duration
            job.row_version += 1
            return job.lease_expires_at

    async def retry(self, *, job_id: str) -> IngestionJob:
        now = self._clock()
        async with self._database.session() as session:
            job = await session.scalar(
                select(IngestionJob)
                .where(IngestionJob.id == job_id)
                .with_for_update()
            )
            if job is None:
                raise IngestionJobNotFoundError()
            if job.status not in {
                IngestionJobStatus.FAILED.value,
                IngestionJobStatus.CANCELLED.value,
            }:
                raise IngestionJobRetryNotAllowedError()
            version = await session.get(DocumentVersion, job.document_version_id)
            if version is None:
                raise IngestionJobNotFoundError("Document version no longer exists")
            if job.job_type in {
                IngestionJobType.INGEST.value,
                IngestionJobType.INDEX.value,
            } and version.ingestion_status == IngestionStatus.DELETED.value:
                raise IngestionJobRetryNotAllowedError()
            job.status = IngestionJobStatus.PENDING.value
            job.attempt_count = 0
            job.available_at = now
            job.claimed_by = None
            job.lease_expires_at = None
            job.started_at = None
            job.finished_at = None
            job.last_error = None
            job.row_version += 1
            if job.job_type == IngestionJobType.INGEST.value:
                version.ingestion_status = IngestionStatus.PENDING.value
                version.error_message = None
                version.row_version += 1
            elif job.job_type == IngestionJobType.INDEX.value:
                if version.ingestion_status != IngestionStatus.READY.value:
                    raise IngestionJobRetryNotAllowedError(
                        "Chunk artifact is not ready"
                    )
                version.indexing_status = IndexingStatus.PENDING.value
                version.index_error_message = None
                version.row_version += 1
            return job

    async def maintain_expired_leases(
        self,
        *,
        limit: int = 200,
    ) -> QueueMaintenanceResult:
        if limit <= 0 or limit > 2_000:
            raise ValueError("Maintenance limit must be between 1 and 2000")
        now = self._clock()
        recovered = 0
        terminal = 0
        async with self._database.session() as session:
            jobs = list(
                (
                    await session.scalars(
                        select(IngestionJob)
                        .where(
                            IngestionJob.status
                            == IngestionJobStatus.RUNNING.value,
                            IngestionJob.lease_expires_at.is_not(None),
                            IngestionJob.lease_expires_at <= now,
                        )
                        .order_by(IngestionJob.lease_expires_at, IngestionJob.id)
                        .limit(limit)
                        .with_for_update(skip_locked=True)
                    )
                ).all()
            )
            for job in jobs:
                version = await session.get(DocumentVersion, job.document_version_id)
                can_retry = job.attempt_count < job.max_attempts
                job.status = IngestionJobStatus.FAILED.value
                job.available_at = now
                job.finished_at = now
                job.claimed_by = None
                job.lease_expires_at = None
                job.last_error = "Worker lease expired"
                job.row_version += 1
                if can_retry:
                    recovered += 1
                else:
                    terminal += 1
                if version is None:
                    continue
                target_status = (
                    IngestionStatus.PENDING.value
                    if can_retry
                    else IngestionStatus.FAILED.value
                )
                if job.job_type == IngestionJobType.INGEST.value:
                    version.ingestion_status = target_status
                    version.error_message = job.last_error
                    version.row_version += 1
                elif job.job_type == IngestionJobType.INDEX.value:
                    version.indexing_status = (
                        IndexingStatus.PENDING.value
                        if can_retry
                        else IndexingStatus.FAILED.value
                    )
                    version.index_error_message = job.last_error
                    version.row_version += 1
        return QueueMaintenanceResult(
            recovered_count=recovered,
            terminal_count=terminal,
        )

    async def succeed(
        self,
        *,
        job_id: str,
        worker_id: str,
        artifact: NormalizedArtifact | IndexArtifact | None = None,
    ) -> None:
        owner = self._worker_id(worker_id)
        now = self._clock()
        async with self._database.session() as session:
            job = await self._owned_running_job(
                session,
                job_id=job_id,
                owner=owner,
                now=now,
            )
            version = await session.get(DocumentVersion, job.document_version_id)
            if version is None:
                raise IngestionJobLeaseLostError("Document version no longer exists")
            job.status = IngestionJobStatus.SUCCEEDED.value
            job.finished_at = now
            job.last_error = None
            job.claimed_by = None
            job.lease_expires_at = None
            job.row_version += 1
            if job.job_type == IngestionJobType.INGEST.value:
                if not isinstance(artifact, NormalizedArtifact):
                    raise ValueError("INGEST jobs require a normalized artifact")
                if version.ingestion_status == IngestionStatus.DELETED.value:
                    raise IngestionJobLeaseLostError("Document version was deleted")
                version.ingestion_status = IngestionStatus.READY.value
                version.error_message = None
                version.parser_tool = artifact.parser_tool.value
                version.normalized_schema_version = artifact.schema_version
                version.parsed_storage_bucket = artifact.storage_bucket
                version.parsed_storage_object_key = artifact.storage_object_key
                version.parsed_sha256 = artifact.sha256
                version.parsed_asset_manifest = list(artifact.asset_object_keys)
                version.chunk_schema_version = artifact.chunk_schema_version
                version.chunk_storage_bucket = artifact.chunk_storage_bucket
                version.chunk_storage_object_key = artifact.chunk_storage_object_key
                version.chunk_sha256 = artifact.chunk_sha256
                version.chunk_count = artifact.chunk_count
                version.chunked_at = now
                version.pending_ocr_count = artifact.pending_ocr_count
                version.completed_ocr_count = artifact.completed_ocr_count
                version.ocr_provider = artifact.ocr_provider
                version.ocr_completed_at = (
                    now if artifact.completed_ocr_count > 0 else None
                )
                version.parsed_at = now
                version.row_version += 1
                index_job = await session.scalar(
                    select(IngestionJob)
                    .where(
                        IngestionJob.document_version_id
                        == job.document_version_id,
                        IngestionJob.job_type == IngestionJobType.INDEX.value,
                    )
                    .with_for_update()
                )
                if index_job is None:
                    session.add(
                        IngestionJob(
                            knowledge_base_id=job.knowledge_base_id,
                            document_id=job.document_id,
                            document_version_id=job.document_version_id,
                            job_type=IngestionJobType.INDEX.value,
                        )
                    )
                else:
                    index_job.status = IngestionJobStatus.PENDING.value
                    index_job.attempt_count = 0
                    index_job.available_at = now
                    index_job.claimed_by = None
                    index_job.lease_expires_at = None
                    index_job.started_at = None
                    index_job.finished_at = None
                    index_job.last_error = None
                    index_job.row_version += 1
            elif job.job_type == IngestionJobType.INDEX.value:
                if not isinstance(artifact, IndexArtifact):
                    raise ValueError("INDEX jobs require an index artifact")
                if version.ingestion_status == IngestionStatus.DELETED.value:
                    raise IngestionJobLeaseLostError("Document version was deleted")
                version.indexing_status = IndexingStatus.READY.value
                version.embedding_provider = artifact.provider
                version.embedding_model = artifact.model
                version.embedding_dimension = artifact.dimension
                version.index_revision = artifact.revision
                version.indexed_point_count = artifact.point_count
                version.indexed_at = now
                version.index_error_message = None
                version.row_version += 1
                document = await session.scalar(
                    select(Document)
                    .where(
                        Document.knowledge_base_id == job.knowledge_base_id,
                        Document.id == job.document_id,
                    )
                    .with_for_update()
                )
                if document is None:
                    raise IngestionJobLeaseLostError("Document no longer exists")
                if document.current_version_number == version.version_number:
                    previous_active_id = document.active_version_id
                    if previous_active_id != version.id:
                        document.active_version_id = version.id
                        document.row_version += 1
                        await bump_knowledge_versions(
                            session,
                            job.knowledge_base_id,
                            content=True,
                        )
                    if previous_active_id and previous_active_id != version.id:
                        await self._enqueue_delete_index(
                            session,
                            knowledge_base_id=job.knowledge_base_id,
                            document_id=job.document_id,
                            document_version_id=previous_active_id,
                            now=now,
                        )
                elif document.active_version_id != version.id:
                    # A newer upload won the race. This immutable stale version
                    # must never become searchable and its points can be removed.
                    await self._enqueue_delete_index(
                        session,
                        knowledge_base_id=job.knowledge_base_id,
                        document_id=job.document_id,
                        document_version_id=version.id,
                        now=now,
                    )

    async def fail(
        self,
        *,
        job_id: str,
        worker_id: str,
        error: str,
    ) -> FailedJobResult:
        owner = self._worker_id(worker_id)
        message = error.strip()[:2000] or "Ingestion worker failed"
        now = self._clock()
        async with self._database.session() as session:
            job = await self._owned_running_job(
                session,
                job_id=job_id,
                owner=owner,
                now=now,
            )
            version = await session.get(DocumentVersion, job.document_version_id)
            will_retry = job.attempt_count < job.max_attempts
            delay = self._retry_base_seconds * (2 ** max(job.attempt_count - 1, 0))
            available_at = now + timedelta(seconds=delay)
            job.status = IngestionJobStatus.FAILED.value
            job.available_at = available_at
            job.finished_at = now
            job.last_error = message
            job.claimed_by = None
            job.lease_expires_at = None
            job.row_version += 1
            if version is not None and job.job_type == IngestionJobType.INGEST.value:
                if version.ingestion_status != IngestionStatus.DELETED.value:
                    version.ingestion_status = (
                        IngestionStatus.PENDING.value
                        if will_retry
                        else IngestionStatus.FAILED.value
                    )
                    version.error_message = message
                    version.row_version += 1
            elif version is not None and job.job_type == IngestionJobType.INDEX.value:
                if version.indexing_status != IndexingStatus.DELETED.value:
                    version.indexing_status = (
                        IndexingStatus.PENDING.value
                        if will_retry
                        else IndexingStatus.FAILED.value
                    )
                    version.index_error_message = message
                    version.row_version += 1
            return FailedJobResult(
                job_id=job.id,
                will_retry=will_retry,
                attempt_count=job.attempt_count,
                available_at=available_at,
            )

    @staticmethod
    async def _enqueue_delete_index(
        session,
        *,
        knowledge_base_id: str,
        document_id: str,
        document_version_id: str,
        now: datetime,
    ) -> IngestionJob:
        existing = await session.scalar(
            select(IngestionJob)
            .where(
                IngestionJob.document_version_id == document_version_id,
                IngestionJob.job_type == IngestionJobType.DELETE_INDEX.value,
            )
            .with_for_update()
        )
        if existing is None:
            existing = IngestionJob(
                knowledge_base_id=knowledge_base_id,
                document_id=document_id,
                document_version_id=document_version_id,
                job_type=IngestionJobType.DELETE_INDEX.value,
            )
            session.add(existing)
        elif existing.status in {
            IngestionJobStatus.FAILED.value,
            IngestionJobStatus.CANCELLED.value,
        }:
            existing.status = IngestionJobStatus.PENDING.value
            existing.attempt_count = 0
            existing.available_at = now
            existing.claimed_by = None
            existing.lease_expires_at = None
            existing.started_at = None
            existing.finished_at = None
            existing.last_error = None
            existing.row_version += 1
        return existing

    @staticmethod
    async def _owned_running_job(
        session,
        *,
        job_id: str,
        owner: str,
        now: datetime,
    ) -> IngestionJob:
        job = await session.scalar(
            select(IngestionJob)
            .where(
                IngestionJob.id == job_id,
                IngestionJob.status == IngestionJobStatus.RUNNING.value,
                IngestionJob.claimed_by == owner,
                IngestionJob.lease_expires_at.is_not(None),
                IngestionJob.lease_expires_at > now,
            )
            .with_for_update()
        )
        if job is None:
            raise IngestionJobLeaseLostError(
                "Worker does not own an active lease for this job"
            )
        return job
