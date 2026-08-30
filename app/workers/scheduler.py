import argparse
import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, update

from app.core.config import Settings
from app.core.database import Database
from app.core.logging import configure_logging
from app.modules.demo.models import (
    AuditLog,
    Citation,
    DemoSession,
    DemoSessionStatus,
)
from app.modules.ingestion.queue import IngestionJobQueue
from app.modules.retrieval.qdrant import build_vector_store
from app.modules.retrieval.reconciliation import IndexReconciler


logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@dataclass(frozen=True)
class SchedulerRunResult:
    recovered_leases: int
    terminal_leases: int
    closed_sessions: int
    deleted_citations: int
    deleted_audit_logs: int
    reconciled_index_versions: int
    index_mismatch_count: int


class MaintenanceScheduler:
    def __init__(
        self,
        *,
        database: Database,
        queue: IngestionJobQueue,
        maintenance_batch_size: int,
        audit_retention_days: int,
        index_reconciler: IndexReconciler | None = None,
    ) -> None:
        if maintenance_batch_size <= 0 or audit_retention_days <= 0:
            raise ValueError("Scheduler limits must be positive")
        self._database = database
        self._queue = queue
        self._batch_size = maintenance_batch_size
        self._audit_retention = timedelta(days=audit_retention_days)
        self._index_reconciler = index_reconciler

    async def run_once(self) -> SchedulerRunResult:
        queue_result = await self._queue.maintain_expired_leases(
            limit=self._batch_size
        )
        now = _utc_now()
        async with self._database.session() as session:
            closed = await session.execute(
                update(DemoSession)
                .where(
                    DemoSession.status == DemoSessionStatus.ACTIVE.value,
                    DemoSession.expires_at <= now,
                )
                .values(
                    status=DemoSessionStatus.CLOSED.value,
                    closed_at=now,
                    updated_at=now,
                )
            )
            citations = await session.execute(
                delete(Citation).where(Citation.expires_at <= now)
            )
            audits = await session.execute(
                delete(AuditLog).where(
                    AuditLog.created_at < now - self._audit_retention
                )
            )
        reconciliation = (
            await self._index_reconciler.run_once(limit=self._batch_size)
            if self._index_reconciler is not None
            else None
        )
        return SchedulerRunResult(
            recovered_leases=queue_result.recovered_count,
            terminal_leases=queue_result.terminal_count,
            closed_sessions=int(closed.rowcount or 0),
            deleted_citations=int(citations.rowcount or 0),
            deleted_audit_logs=int(audits.rowcount or 0),
            reconciled_index_versions=(
                reconciliation.scanned_count if reconciliation else 0
            ),
            index_mismatch_count=(
                reconciliation.mismatch_count if reconciliation else 0
            ),
        )

    async def run_forever(
        self,
        *,
        poll_seconds: float,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        if poll_seconds <= 0:
            raise ValueError("Scheduler poll interval must be positive")
        stop = stop_event or asyncio.Event()
        while not stop.is_set():
            result = await self.run_once()
            logger.info("scheduler run completed result=%s", result)
            try:
                await asyncio.wait_for(stop.wait(), timeout=poll_seconds)
            except TimeoutError:
                pass


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run maintenance reconciliation")
    parser.add_argument("--once", action="store_true")
    return parser.parse_args()


async def _run(arguments: argparse.Namespace) -> None:
    settings = Settings()
    configure_logging(settings.log_level)
    database = Database(settings)
    queue = IngestionJobQueue(
        database=database,
        lease_seconds=settings.ingestion_worker_lease_seconds,
        retry_base_seconds=settings.ingestion_worker_retry_base_seconds,
    )
    scheduler = MaintenanceScheduler(
        database=database,
        queue=queue,
        maintenance_batch_size=settings.scheduler_maintenance_batch_size,
        audit_retention_days=settings.audit_retention_days,
        index_reconciler=(
            IndexReconciler(database=database, vector_store=vector_store)
            if (vector_store := build_vector_store(settings)) is not None
            else None
        ),
    )
    try:
        if arguments.once:
            logger.info("scheduler run completed result=%s", await scheduler.run_once())
        else:
            await scheduler.run_forever(poll_seconds=settings.scheduler_poll_seconds)
    finally:
        await database.dispose()


def main() -> None:
    try:
        asyncio.run(_run(_arguments()))
    except KeyboardInterrupt:
        logger.info("maintenance scheduler stopped")


if __name__ == "__main__":
    main()
