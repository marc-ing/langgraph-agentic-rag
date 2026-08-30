import hashlib
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_database_session
from app.modules.admin.auth import AdminSession, require_admin, require_csrf
from app.modules.admin.query_service import (
    list_folders,
    get_audit_log,
    get_ingestion_job,
    list_audit_logs,
    list_change_events,
    list_documents,
    list_document_versions,
    list_grants,
    list_groups,
    list_knowledge_bases,
    list_ingestion_jobs,
    list_users,
)
from app.modules.admin.schemas import (
    ApiResponse,
    ChangeEventCreate,
    FolderCreate,
    FolderMove,
    FolderRename,
    DocumentMove,
    DocumentRename,
    EvaluationRunRequest,
    GrantChange,
    GroupCreate,
    GroupMemberChange,
    GroupStatusUpdate,
    KnowledgeBaseCreate,
    RetrievalQuery,
    UserCreate,
    UserStatusUpdate,
)
from app.modules.identity.models import GroupStatus, UserStatus
from app.modules.document.service import (
    DocumentTooLargeError,
    PreparedDocumentUpload,
)
from app.modules.document.models import IngestionJobStatus, IngestionJobType
from app.modules.identity.service import (
    add_group_member,
    create_group,
    create_user,
    delete_group,
    delete_user,
    remove_group_member,
    set_group_status,
    set_user_status,
)
from app.modules.knowledge.service import (
    create_folder,
    create_knowledge_base,
    delete_knowledge_base,
    delete_folder,
    folder_deletion_scope,
    move_folder,
    rename_folder,
)
from app.modules.permission.service import (
    build_authorization_context,
    grant_group_folder,
    grant_user_folder,
    revoke_group_folder,
    revoke_user_folder,
)
from app.modules.retrieval.service import RetrievalUnavailableError
from app.modules.demo.models import AuditDecision
from app.modules.demo.service import ResourceNotFoundError
from app.modules.events.service import record_change_event
from app.modules.agent.service import AgentUnavailableError
from app.modules.evaluation.service import RagEvaluator
from app.modules.provider_config.schemas import (
    ProviderConnectionTestRequest,
    ProviderSettingsUpdate,
)
from app.modules.provider_config.service import (
    cipher_from_settings,
    load_provider_settings,
    save_provider_settings,
    probe_provider_connection,
)


router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])


UPLOAD_READ_SIZE = 1024 * 1024


@router.get("/provider-settings", response_model=ApiResponse)
async def provider_settings(
    request: Request,
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    settings = request.app.state.settings
    resolved = await load_provider_settings(
        session,
        settings=settings,
        cipher=cipher_from_settings(settings),
    )
    data = resolved.public_dict()
    data["infrastructure"] = {
        "qdrant_enabled": settings.qdrant_enabled,
        "qdrant_collection": settings.qdrant_collection,
    }
    return envelope(request, data)


@router.put("/provider-settings", response_model=ApiResponse)
async def update_provider_settings(
    payload: ProviderSettingsUpdate,
    request: Request,
    admin: AdminSession = Depends(require_csrf),
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    settings = request.app.state.settings
    resolved = await save_provider_settings(
        session,
        settings=settings,
        cipher=cipher_from_settings(settings),
        payload=payload,
        updated_by=admin.username,
    )
    data = resolved.public_dict()
    data["infrastructure"] = {
        "qdrant_enabled": settings.qdrant_enabled,
        "qdrant_collection": settings.qdrant_collection,
    }
    return envelope(request, data)


@router.post("/provider-settings/test", response_model=ApiResponse)
async def test_model_provider_connection(
    payload: ProviderConnectionTestRequest,
    request: Request,
    _: AdminSession = Depends(require_csrf),
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    settings = request.app.state.settings
    result = await probe_provider_connection(
        session,
        settings=settings,
        cipher=cipher_from_settings(settings),
        payload=payload,
    )
    return envelope(request, result.public_dict())


@router.post("/index-reconciliation", response_model=ApiResponse)
async def reconcile_indexes(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=2_000)] = 200,
    _: AdminSession = Depends(require_csrf),
) -> ApiResponse:
    reconciler = request.app.state.index_reconciler
    if reconciler is None:
        raise RetrievalUnavailableError()
    result = await reconciler.run_once(limit=limit)
    return envelope(
        request,
        {
            "scanned_count": result.scanned_count,
            "mismatch_count": result.mismatch_count,
            "mismatches": [
                {
                    "knowledge_base_id": item.knowledge_base_id,
                    "document_id": item.document_id,
                    "document_version_id": item.document_version_id,
                    "expected_point_count": item.expected_point_count,
                    "actual_point_count": item.actual_point_count,
                }
                for item in result.mismatches
            ],
        },
    )


@router.post("/evaluations/run", response_model=ApiResponse)
async def run_evaluation(
    payload: EvaluationRunRequest,
    request: Request,
    _: AdminSession = Depends(require_csrf),
) -> ApiResponse:
    runtime = request.app.state.provider_runtime
    agent = (
        await runtime.agent_service()
        if runtime is not None
        else request.app.state.agent_service
    )
    if agent is None:
        raise AgentUnavailableError()
    report = await RagEvaluator(agent).run(
        knowledge_base_id=payload.knowledge_base_id,
        user_id=payload.user_id,
        cases=tuple(payload.cases),
    )
    return envelope(request, report.model_dump(mode="json"))


@router.get("/change-events", response_model=ApiResponse)
async def change_events(
    request: Request,
    source: str | None = None,
    entity_key: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    items = await list_change_events(
        session,
        source=source,
        entity_key=entity_key,
        limit=limit,
        offset=offset,
    )
    return envelope(request, {"items": items, "limit": limit, "offset": offset})


@router.post("/change-events", response_model=ApiResponse, status_code=202)
async def accept_change_event(
    payload: ChangeEventCreate,
    request: Request,
    _: AdminSession = Depends(require_csrf),
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    result = await record_change_event(
        session,
        source=payload.source,
        event_id=payload.event_id,
        entity_type=payload.entity_type,
        entity_key=payload.entity_key,
        event_type=payload.event_type,
        sequence_number=payload.sequence_number,
        payload=payload.payload,
        occurred_at=payload.occurred_at,
    )
    return envelope(
        request,
        {
            "id": result.event.id,
            "status": result.event.status,
            "duplicate": result.duplicate,
            "stale": result.stale,
            "payload_sha256": result.event.payload_sha256,
        },
    )


@router.get("/audit-logs", response_model=ApiResponse)
async def audit_logs(
    request: Request,
    user_id: str | None = None,
    decision: AuditDecision | None = None,
    request_id: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    items = await list_audit_logs(
        session,
        user_id=user_id,
        decision=decision.value if decision else None,
        request_id=request_id,
        limit=limit,
        offset=offset,
    )
    return envelope(request, {"items": items, "limit": limit, "offset": offset})


@router.get("/audit-logs/{audit_id}", response_model=ApiResponse)
async def audit_log_detail(
    audit_id: str,
    request: Request,
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    item = await get_audit_log(session, audit_id)
    if item is None:
        raise ResourceNotFoundError()
    return envelope(request, item)


def envelope(request: Request, data) -> ApiResponse:
    return ApiResponse(data=data, request_id=request.state.request_id)


async def prepare_upload(
    file: UploadFile,
    *,
    max_upload_bytes: int,
) -> PreparedDocumentUpload:
    size_bytes = 0
    digest = hashlib.sha256()
    while chunk := await file.read(UPLOAD_READ_SIZE):
        size_bytes += len(chunk)
        if size_bytes > max_upload_bytes:
            raise DocumentTooLargeError()
        digest.update(chunk)
    await file.seek(0)
    return PreparedDocumentUpload(
        original_filename=file.filename or "",
        content_type=file.content_type or "application/octet-stream",
        size_bytes=size_bytes,
        sha256=digest.hexdigest(),
        stream=file.file,
    )


@router.get("/knowledge-bases", response_model=ApiResponse)
async def knowledge_bases(
    request: Request,
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    return envelope(request, await list_knowledge_bases(session))


@router.post("/knowledge-bases", response_model=ApiResponse, status_code=201)
async def create_knowledge_base_endpoint(
    payload: KnowledgeBaseCreate,
    request: Request,
    _: AdminSession = Depends(require_csrf),
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    result = await create_knowledge_base(
        session,
        name=payload.name,
        root_name=payload.root_name,
    )
    return envelope(
        request,
        {
            "knowledge_base": {
                "id": result.knowledge_base.id,
                "name": result.knowledge_base.name,
                "root_folder_id": result.root_folder.id,
                "permission_version": result.knowledge_base.permission_version,
                "content_version": result.knowledge_base.content_version,
                "status": result.knowledge_base.status,
            },
            "root_folder": {
                "id": result.root_folder.id,
                "parent_id": None,
                "name": result.root_folder.name,
                "is_root": True,
                "status": result.root_folder.status,
                "depth": 0,
            },
        },
    )


@router.delete("/knowledge-bases/{knowledge_base_id}", response_model=ApiResponse)
async def delete_knowledge_base_endpoint(
    knowledge_base_id: str,
    request: Request,
    _: AdminSession = Depends(require_csrf),
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    await request.app.state.document_service.remove_knowledge_base_objects(
        knowledge_base_id=knowledge_base_id,
    )
    result = await delete_knowledge_base(
        session,
        knowledge_base_id=knowledge_base_id,
    )
    return envelope(
        request,
        {
            "id": result.knowledge_base_id,
            "deleted": True,
            "deleted_folder_count": result.deleted_folder_count,
        },
    )
@router.get("/knowledge-bases/{knowledge_base_id}/folders", response_model=ApiResponse)
async def folders(
    knowledge_base_id: str,
    request: Request,
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    return envelope(request, await list_folders(session, knowledge_base_id))


@router.post(
    "/knowledge-bases/{knowledge_base_id}/folders",
    response_model=ApiResponse,
    status_code=201,
)
async def create_folder_endpoint(
    knowledge_base_id: str,
    payload: FolderCreate,
    request: Request,
    _: AdminSession = Depends(require_csrf),
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    result = await create_folder(
        session,
        knowledge_base_id=knowledge_base_id,
        parent_id=payload.parent_id,
        name=payload.name,
    )
    return envelope(
        request,
        {
            "folder_id": result.folder.id,
            "changed": result.changed,
            "permission_version": result.versions.permission_version,
            "content_version": result.versions.content_version,
        },
    )


@router.post(
    "/knowledge-bases/{knowledge_base_id}/folders/{folder_id}/move",
    response_model=ApiResponse,
)
async def move_folder_endpoint(
    knowledge_base_id: str,
    folder_id: str,
    payload: FolderMove,
    request: Request,
    _: AdminSession = Depends(require_csrf),
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    result = await move_folder(
        session,
        knowledge_base_id=knowledge_base_id,
        folder_id=folder_id,
        target_parent_id=payload.target_parent_id,
    )
    return envelope(
        request,
        {
            "folder_id": result.folder.id,
            "changed": result.changed,
            "permission_version": result.versions.permission_version,
            "content_version": result.versions.content_version,
        },
    )


@router.patch(
    "/knowledge-bases/{knowledge_base_id}/folders/{folder_id}",
    response_model=ApiResponse,
)
async def rename_folder_endpoint(
    knowledge_base_id: str,
    folder_id: str,
    payload: FolderRename,
    request: Request,
    _: AdminSession = Depends(require_csrf),
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    result = await rename_folder(
        session,
        knowledge_base_id=knowledge_base_id,
        folder_id=folder_id,
        name=payload.name,
    )
    return envelope(
        request,
        {
            "folder_id": result.folder.id,
            "name": result.folder.name,
            "changed": result.changed,
            "content_version": result.versions.content_version,
        },
    )


@router.delete(
    "/knowledge-bases/{knowledge_base_id}/folders/{folder_id}",
    response_model=ApiResponse,
)
async def delete_folder_endpoint(
    knowledge_base_id: str,
    folder_id: str,
    request: Request,
    recursive: bool = False,
    _: AdminSession = Depends(require_csrf),
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    folder_ids, _ = await folder_deletion_scope(
        session,
        knowledge_base_id=knowledge_base_id,
        folder_id=folder_id,
        recursive=recursive,
        lock=True,
    )
    removed_object_count = await request.app.state.document_service.remove_folder_objects(
        knowledge_base_id=knowledge_base_id,
        folder_ids=folder_ids,
    )
    result = await delete_folder(
        session,
        knowledge_base_id=knowledge_base_id,
        folder_id=folder_id,
        recursive=recursive,
    )
    return envelope(
        request,
        {
            "folder_id": result.folder_id,
            "deleted": True,
            "deleted_folder_count": result.deleted_folder_count,
            "deleted_document_count": result.deleted_document_count,
            "removed_object_count": removed_object_count,
            "permission_version": result.versions.permission_version,
            "content_version": result.versions.content_version,
        },
    )


@router.get(
    "/knowledge-bases/{knowledge_base_id}/documents",
    response_model=ApiResponse,
)
async def documents(
    knowledge_base_id: str,
    request: Request,
    folder_id: str | None = None,
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    return envelope(
        request,
        await list_documents(
            session,
            knowledge_base_id,
            folder_id=folder_id,
        ),
    )


@router.get(
    "/knowledge-bases/{knowledge_base_id}/documents/{document_id}/chunks",
    response_model=ApiResponse,
)
async def document_chunks(
    knowledge_base_id: str,
    document_id: str,
    request: Request,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> ApiResponse:
    artifact = await request.app.state.document_service.get_chunk_artifact(
        knowledge_base_id=knowledge_base_id,
        document_id=document_id,
    )
    chunks = artifact.chunks[:limit]
    return envelope(
        request,
        {
            "schema_version": artifact.schema_version,
            "chunking_revision": artifact.chunking_revision,
            "document_id": artifact.document_id,
            "document_version_id": artifact.document_version_id,
            "folder_scope_id": artifact.folder_scope_id,
            "chunk_count": artifact.chunk_count,
            "max_chars": artifact.max_chars,
            "overlap_chars": artifact.overlap_chars,
            "truncated": artifact.chunk_count > len(chunks),
            "chunks": [chunk.model_dump(mode="json") for chunk in chunks],
        },
    )


@router.get(
    "/knowledge-bases/{knowledge_base_id}/documents/{document_id}/versions",
    response_model=ApiResponse,
)
async def document_versions(
    knowledge_base_id: str,
    document_id: str,
    request: Request,
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    return envelope(
        request,
        await list_document_versions(session, knowledge_base_id, document_id),
    )


@router.patch(
    "/knowledge-bases/{knowledge_base_id}/documents/{document_id}",
    response_model=ApiResponse,
)
async def rename_document_endpoint(
    knowledge_base_id: str,
    document_id: str,
    payload: DocumentRename,
    request: Request,
    _: AdminSession = Depends(require_csrf),
) -> ApiResponse:
    result = await request.app.state.document_service.rename_document(
        knowledge_base_id=knowledge_base_id,
        document_id=document_id,
        name=payload.name,
        expected_row_version=payload.expected_row_version,
    )
    return envelope(
        request,
        {
            "id": result.document.id,
            "name": result.document.name,
            "row_version": result.document.row_version,
            "changed": result.changed,
            "content_version": result.versions.content_version,
        },
    )


@router.post(
    "/knowledge-bases/{knowledge_base_id}/documents/{document_id}/move",
    response_model=ApiResponse,
)
async def move_document_endpoint(
    knowledge_base_id: str,
    document_id: str,
    payload: DocumentMove,
    request: Request,
    _: AdminSession = Depends(require_csrf),
) -> ApiResponse:
    result = await request.app.state.document_service.move_document(
        knowledge_base_id=knowledge_base_id,
        document_id=document_id,
        target_folder_id=payload.target_folder_id,
        expected_row_version=payload.expected_row_version,
    )
    return envelope(
        request,
        {
            "id": result.document.id,
            "folder_id": result.document.folder_id,
            "active_version_id": result.document.active_version_id,
            "row_version": result.document.row_version,
            "changed": result.changed,
            "reprocessing_required": result.reprocessing_required,
            "permission_version": result.versions.permission_version,
            "content_version": result.versions.content_version,
        },
    )


@router.post(
    "/knowledge-bases/{knowledge_base_id}/folders/{folder_id}/documents",
    response_model=ApiResponse,
    status_code=201,
)
async def upload_document_endpoint(
    knowledge_base_id: str,
    folder_id: str,
    request: Request,
    file: Annotated[UploadFile, File()],
    admin: AdminSession = Depends(require_csrf),
) -> ApiResponse:
    upload = await prepare_upload(
        file,
        max_upload_bytes=request.app.state.settings.document_max_upload_bytes,
    )
    result = await request.app.state.document_service.create_document(
        knowledge_base_id=knowledge_base_id,
        folder_id=folder_id,
        upload=upload,
        created_by=admin.username,
    )
    return envelope(
        request,
        {
            "id": result.document.id,
            "folder_id": result.document.folder_id,
            "name": result.document.name,
            "status": result.document.status,
            "current_version_number": result.document.current_version_number,
            "version_id": result.version.id,
            "ingestion_status": result.version.ingestion_status,
            "indexing_status": result.version.indexing_status,
            "pending_ocr_count": result.version.pending_ocr_count,
            "completed_ocr_count": result.version.completed_ocr_count,
            "ocr_provider": result.version.ocr_provider,
            "size_bytes": result.version.size_bytes,
            "content_version": result.versions.content_version,
        },
    )


@router.post(
    "/knowledge-bases/{knowledge_base_id}/documents/{document_id}/versions",
    response_model=ApiResponse,
    status_code=201,
)
async def upload_document_version_endpoint(
    knowledge_base_id: str,
    document_id: str,
    request: Request,
    file: Annotated[UploadFile, File()],
    admin: AdminSession = Depends(require_csrf),
) -> ApiResponse:
    upload = await prepare_upload(
        file,
        max_upload_bytes=request.app.state.settings.document_max_upload_bytes,
    )
    result = await request.app.state.document_service.create_version(
        knowledge_base_id=knowledge_base_id,
        document_id=document_id,
        upload=upload,
        created_by=admin.username,
    )
    return envelope(
        request,
        {
            "id": result.document.id,
            "folder_id": result.document.folder_id,
            "name": result.document.name,
            "status": result.document.status,
            "current_version_number": result.document.current_version_number,
            "version_id": result.version.id,
            "ingestion_status": result.version.ingestion_status,
            "indexing_status": result.version.indexing_status,
            "pending_ocr_count": result.version.pending_ocr_count,
            "completed_ocr_count": result.version.completed_ocr_count,
            "ocr_provider": result.version.ocr_provider,
            "size_bytes": result.version.size_bytes,
            "content_version": result.versions.content_version,
        },
    )


@router.delete(
    "/knowledge-bases/{knowledge_base_id}/documents/{document_id}",
    response_model=ApiResponse,
)
async def delete_document_endpoint(
    knowledge_base_id: str,
    document_id: str,
    request: Request,
    _: AdminSession = Depends(require_csrf),
) -> ApiResponse:
    result = await request.app.state.document_service.delete_document(
        knowledge_base_id=knowledge_base_id,
        document_id=document_id,
    )
    return envelope(
        request,
        {
            "id": result.document_id,
            "deleted": True,
            "changed": result.changed,
            "cleanup_succeeded": result.cleanup_succeeded,
            "cleanup_pending": result.cleanup_pending,
            "content_version": result.versions.content_version,
        },
    )


@router.get("/ingestion-jobs", response_model=ApiResponse)
async def ingestion_jobs(
    request: Request,
    knowledge_base_id: str | None = None,
    document_id: str | None = None,
    status_filter: IngestionJobStatus | None = Query(default=None, alias="status"),
    job_type: IngestionJobType | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    items = await list_ingestion_jobs(
        session,
        knowledge_base_id=knowledge_base_id,
        document_id=document_id,
        status=status_filter.value if status_filter else None,
        job_type=job_type.value if job_type else None,
        limit=limit,
        offset=offset,
    )
    return envelope(request, {"items": items, "limit": limit, "offset": offset})


@router.get("/ingestion-jobs/{job_id}", response_model=ApiResponse)
async def ingestion_job_detail(
    job_id: str,
    request: Request,
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    item = await get_ingestion_job(session, job_id)
    if item is None:
        raise ResourceNotFoundError()
    return envelope(request, item)


@router.post("/ingestion-jobs/{job_id}/retry", response_model=ApiResponse)
async def retry_ingestion_job(
    job_id: str,
    request: Request,
    _: AdminSession = Depends(require_csrf),
) -> ApiResponse:
    job = await request.app.state.ingestion_queue.retry(job_id=job_id)
    return envelope(
        request,
        {"id": job.id, "status": job.status, "attempt_count": job.attempt_count},
    )


@router.get("/users", response_model=ApiResponse)
async def users(
    request: Request,
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    return envelope(request, await list_users(session))


@router.post("/users", response_model=ApiResponse, status_code=201)
async def create_user_endpoint(
    payload: UserCreate,
    request: Request,
    _: AdminSession = Depends(require_csrf),
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    user = await create_user(
        session,
        username=payload.username,
        display_name=payload.display_name,
    )
    return envelope(
        request,
        {
            "id": user.id,
            "username": user.username,
            "display_name": user.display_name,
            "status": user.status,
        },
    )


@router.delete("/users/{user_id}", response_model=ApiResponse)
async def delete_user_endpoint(
    user_id: str,
    request: Request,
    _: AdminSession = Depends(require_csrf),
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    result = await delete_user(session, user_id=user_id)
    return envelope(
        request,
        {
            "id": result.entity_id,
            "deleted": True,
            "affected_knowledge_base_ids": [
                change.knowledge_base_id for change in result.affected_knowledge_bases
            ],
        },
    )
@router.patch("/users/{user_id}/status", response_model=ApiResponse)
async def update_user_status_endpoint(
    user_id: str,
    payload: UserStatusUpdate,
    request: Request,
    _: AdminSession = Depends(require_csrf),
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    result = await set_user_status(
        session,
        user_id=user_id,
        status=UserStatus(payload.status),
    )
    return envelope(
        request,
        {
            "id": result.entity_id,
            "status": result.status,
            "changed": result.changed,
            "affected_knowledge_base_ids": [
                change.knowledge_base_id for change in result.affected_knowledge_bases
            ],
        },
    )


@router.get("/groups", response_model=ApiResponse)
async def groups(
    request: Request,
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    return envelope(request, await list_groups(session))


@router.post("/groups", response_model=ApiResponse, status_code=201)
async def create_group_endpoint(
    payload: GroupCreate,
    request: Request,
    _: AdminSession = Depends(require_csrf),
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    group = await create_group(
        session,
        name=payload.name,
        description=payload.description,
    )
    return envelope(
        request,
        {
            "id": group.id,
            "name": group.name,
            "description": group.description,
            "status": group.status,
            "member_ids": [],
        },
    )


@router.delete("/groups/{group_id}", response_model=ApiResponse)
async def delete_group_endpoint(
    group_id: str,
    request: Request,
    _: AdminSession = Depends(require_csrf),
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    result = await delete_group(session, group_id=group_id)
    return envelope(
        request,
        {
            "id": result.entity_id,
            "deleted": True,
            "affected_knowledge_base_ids": [
                change.knowledge_base_id for change in result.affected_knowledge_bases
            ],
        },
    )
@router.patch("/groups/{group_id}/status", response_model=ApiResponse)
async def update_group_status_endpoint(
    group_id: str,
    payload: GroupStatusUpdate,
    request: Request,
    _: AdminSession = Depends(require_csrf),
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    result = await set_group_status(
        session,
        group_id=group_id,
        status=GroupStatus(payload.status),
    )
    return envelope(
        request,
        {
            "id": result.entity_id,
            "status": result.status,
            "changed": result.changed,
            "affected_knowledge_base_ids": [
                change.knowledge_base_id for change in result.affected_knowledge_bases
            ],
        },
    )


@router.post("/groups/{group_id}/members", response_model=ApiResponse)
async def add_group_member_endpoint(
    group_id: str,
    payload: GroupMemberChange,
    request: Request,
    _: AdminSession = Depends(require_csrf),
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    result = await add_group_member(session, group_id=group_id, user_id=payload.user_id)
    return envelope(request, {"changed": result.changed})


@router.delete("/groups/{group_id}/members/{user_id}", response_model=ApiResponse)
async def remove_group_member_endpoint(
    group_id: str,
    user_id: str,
    request: Request,
    _: AdminSession = Depends(require_csrf),
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    result = await remove_group_member(session, group_id=group_id, user_id=user_id)
    return envelope(request, {"changed": result.changed})


@router.get("/knowledge-bases/{knowledge_base_id}/grants", response_model=ApiResponse)
async def grants(
    knowledge_base_id: str,
    request: Request,
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    return envelope(request, await list_grants(session, knowledge_base_id))


@router.post("/knowledge-bases/{knowledge_base_id}/grants", response_model=ApiResponse)
async def grant_folder_endpoint(
    knowledge_base_id: str,
    payload: GrantChange,
    request: Request,
    admin: AdminSession = Depends(require_csrf),
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    if payload.principal_type == "USER":
        result = await grant_user_folder(
            session,
            knowledge_base_id=knowledge_base_id,
            folder_id=payload.folder_id,
            user_id=payload.principal_id,
            granted_by=admin.username,
        )
    else:
        result = await grant_group_folder(
            session,
            knowledge_base_id=knowledge_base_id,
            folder_id=payload.folder_id,
            group_id=payload.principal_id,
            granted_by=admin.username,
        )
    return envelope(
        request,
        {
            "changed": result.changed,
            "permission_version": result.versions.permission_version,
        },
    )


@router.delete(
    "/knowledge-bases/{knowledge_base_id}/grants/{principal_type}/{principal_id}/folders/{folder_id}",
    response_model=ApiResponse,
)
async def revoke_folder_endpoint(
    knowledge_base_id: str,
    principal_type: Literal["USER", "GROUP"],
    principal_id: str,
    folder_id: str,
    request: Request,
    _: AdminSession = Depends(require_csrf),
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    if principal_type == "USER":
        result = await revoke_user_folder(
            session,
            knowledge_base_id=knowledge_base_id,
            folder_id=folder_id,
            user_id=principal_id,
        )
    else:
        result = await revoke_group_folder(
            session,
            knowledge_base_id=knowledge_base_id,
            folder_id=folder_id,
            group_id=principal_id,
        )
    return envelope(
        request,
        {
            "changed": result.changed,
            "permission_version": result.versions.permission_version,
        },
    )


@router.get(
    "/knowledge-bases/{knowledge_base_id}/authorization/{user_id}",
    response_model=ApiResponse,
)
async def authorization_preview(
    knowledge_base_id: str,
    user_id: str,
    request: Request,
    session: AsyncSession = Depends(get_database_session),
) -> ApiResponse:
    context = await build_authorization_context(
        session,
        knowledge_base_id=knowledge_base_id,
        user_id=user_id,
    )
    return envelope(
        request,
        {
            "knowledge_base_id": context.knowledge_base_id,
            "user_id": context.user_id,
            "active_group_ids": context.active_group_ids,
            "allowed_folder_ids": context.allowed_folder_ids,
            "permission_version": context.permission_version,
        },
    )


@router.post(
    "/knowledge-bases/{knowledge_base_id}/retrieval/{user_id}",
    response_model=ApiResponse,
)
async def permission_aware_retrieval(
    knowledge_base_id: str,
    user_id: str,
    payload: RetrievalQuery,
    request: Request,
    _: AdminSession = Depends(require_csrf),
) -> ApiResponse:
    runtime = request.app.state.provider_runtime
    service = (
        await runtime.retrieval_service()
        if runtime is not None
        else request.app.state.retrieval_service
    )
    if service is None:
        raise RetrievalUnavailableError()
    result = await service.search(
        knowledge_base_id=knowledge_base_id,
        user_id=user_id,
        query=payload.query,
        limit=payload.limit,
    )
    return envelope(
        request,
        {
            "knowledge_base_id": result.knowledge_base_id,
            "user_id": result.user_id,
            "query": result.query,
            "permission_version": result.permission_version,
            "allowed_folder_ids": result.allowed_folder_ids,
            "vector_candidate_count": result.vector_candidate_count,
            "rejected_candidate_count": result.rejected_candidate_count,
            "permission_changed_during_query": result.permission_changed_during_query,
            "retrieval_mode": result.retrieval_mode,
            "rerank_model": result.rerank_model,
            "result_count": len(result.chunks),
            "chunks": [
                {
                    "chunk_id": chunk.chunk_id,
                    "score": chunk.score,
                    "fusion_score": chunk.fusion_score,
                    "rerank_score": chunk.rerank_score,
                    "text": chunk.text,
                    "text_sha256": chunk.text_sha256,
                    "ordinal": chunk.ordinal,
                    "heading_path": chunk.heading_path,
                    "source_refs": chunk.source_refs,
                    "knowledge_base_id": chunk.knowledge_base_id,
                    "folder_scope_id": chunk.folder_scope_id,
                    "document_id": chunk.document_id,
                    "document_version_id": chunk.document_version_id,
                    "document_name": chunk.document_name,
                    "version_number": chunk.version_number,
                }
                for chunk in result.chunks
            ],
        },
    )
