from typing import Literal

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import DatabaseUnavailableError, get_database_session
from app.modules.demo.models import AuditLog
from app.modules.document.models import Document, DocumentStatus, DocumentVersion, IngestionJob
from app.modules.document.storage import ObjectStorageUnavailableError
from app.modules.events.models import ChangeEvent
from app.modules.retrieval.qdrant import VectorStoreUnavailableError


router = APIRouter(prefix="/health")
metrics_router = APIRouter()


class LiveHealthData(BaseModel):
    status: Literal["ok"] = "ok"
    service: str
    version: str


class ReadyHealthData(BaseModel):
    status: Literal["ready", "not_ready"]
    checks: dict[str, str]


class LiveHealthResponse(BaseModel):
    data: LiveHealthData
    request_id: str


class ReadyHealthResponse(BaseModel):
    data: ReadyHealthData
    request_id: str


@router.get("/live", response_model=LiveHealthResponse)
async def liveness(request: Request) -> LiveHealthResponse:
    settings = request.app.state.settings
    return LiveHealthResponse(
        data=LiveHealthData(
            service=settings.app_name,
            version=settings.app_version,
        ),
        request_id=request.state.request_id,
    )


@router.get("/ready", response_model=ReadyHealthResponse)
async def readiness(request: Request, response: Response) -> ReadyHealthResponse:
    checks: dict[str, str] = {}
    try:
        await request.app.state.database.ping()
    except DatabaseUnavailableError:
        checks["mysql"] = "error"
    else:
        checks["mysql"] = "ok"

    try:
        await request.app.state.object_storage.initialize()
        await request.app.state.object_storage.ping()
    except ObjectStorageUnavailableError:
        checks["minio"] = "error"
    else:
        checks["minio"] = "ok"

    if request.app.state.settings.qdrant_enabled:
        vector_store = request.app.state.vector_store
        if vector_store is None:
            checks["qdrant"] = "error"
        else:
            try:
                await vector_store.ping()
            except VectorStoreUnavailableError:
                checks["qdrant"] = "error"
            else:
                checks["qdrant"] = "ok"

    ready = all(result == "ok" for result in checks.values())
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadyHealthResponse(
        data=ReadyHealthData(
            status="ready" if ready else "not_ready",
            checks=checks,
        ),
        request_id=request.state.request_id,
    )


@metrics_router.get("/metrics", response_class=PlainTextResponse)
async def metrics(
    request: Request,
    session: AsyncSession = Depends(get_database_session),
) -> PlainTextResponse:
    lines = request.app.state.metrics.render_http()
    lines.extend(
        [
            "# HELP rag_active_documents Current active document count.",
            "# TYPE rag_active_documents gauge",
            f"rag_active_documents {int(await session.scalar(select(func.count()).select_from(Document).where(Document.status == DocumentStatus.ACTIVE.value)) or 0)}",
            "# HELP rag_ingestion_jobs Current jobs by type and status.",
            "# TYPE rag_ingestion_jobs gauge",
        ]
    )
    job_rows = (
        await session.execute(
            select(IngestionJob.job_type, IngestionJob.status, func.count())
            .group_by(IngestionJob.job_type, IngestionJob.status)
        )
    ).all()
    lines.extend(
        f'rag_ingestion_jobs{{job_type="{job_type}",status="{job_status}"}} {count}'
        for job_type, job_status, count in job_rows
    )
    lines.extend(
        [
            "# HELP rag_document_versions Current versions by processing state.",
            "# TYPE rag_document_versions gauge",
        ]
    )
    version_rows = (
        await session.execute(
            select(
                DocumentVersion.ingestion_status,
                DocumentVersion.indexing_status,
                func.count(),
            ).group_by(
                DocumentVersion.ingestion_status,
                DocumentVersion.indexing_status,
            )
        )
    ).all()
    lines.extend(
        f'rag_document_versions{{ingestion_status="{ingestion_status}",indexing_status="{indexing_status}"}} {count}'
        for ingestion_status, indexing_status, count in version_rows
    )
    event_rows = (
        await session.execute(
            select(ChangeEvent.status, func.count()).group_by(ChangeEvent.status)
        )
    ).all()
    lines.append("# TYPE rag_change_events gauge")
    lines.extend(
        f'rag_change_events{{status="{event_status}"}} {count}'
        for event_status, count in event_rows
    )
    audit_rows = (
        await session.execute(
            select(AuditLog.decision, func.count()).group_by(AuditLog.decision)
        )
    ).all()
    lines.append("# TYPE rag_audit_decisions gauge")
    lines.extend(
        f'rag_audit_decisions{{decision="{decision}"}} {count}'
        for decision, count in audit_rows
    )
    return PlainTextResponse(
        "\n".join(lines) + "\n",
        media_type="text/plain; version=0.0.4; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )
