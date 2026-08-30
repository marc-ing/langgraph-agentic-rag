from collections import defaultdict
from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.document.models import (
    Document,
    DocumentStatus,
    DocumentVersion,
    IngestionJob,
)
from app.modules.demo.models import AuditLog
from app.modules.events.models import ChangeEvent
from app.modules.identity.models import GroupMember, KnowledgeUser, UserGroup
from app.modules.knowledge.models import Folder, FolderClosure, KnowledgeBase
from app.modules.permission.models import FolderGroupGrant, FolderUserGrant
from app.modules.permission.versioning import KnowledgeBaseNotFoundError


async def list_knowledge_bases(session: AsyncSession) -> list[dict[str, Any]]:
    items = (
        await session.scalars(
            select(KnowledgeBase).order_by(KnowledgeBase.created_at, KnowledgeBase.id)
        )
    ).all()
    return [
        {
            "id": item.id,
            "name": item.name,
            "root_folder_id": item.root_folder_id,
            "permission_version": item.permission_version,
            "content_version": item.content_version,
            "status": item.status,
        }
        for item in items
    ]


async def list_folders(
    session: AsyncSession,
    knowledge_base_id: str,
) -> list[dict[str, Any]]:
    knowledge_base = await session.get(KnowledgeBase, knowledge_base_id)
    if knowledge_base is None or knowledge_base.root_folder_id is None:
        raise KnowledgeBaseNotFoundError()
    rows = (
        await session.execute(
            select(Folder, FolderClosure.depth)
            .join(
                FolderClosure,
                and_(
                    FolderClosure.knowledge_base_id == Folder.knowledge_base_id,
                    FolderClosure.descendant_id == Folder.id,
                    FolderClosure.ancestor_id == knowledge_base.root_folder_id,
                ),
            )
            .where(Folder.knowledge_base_id == knowledge_base_id)
            .order_by(FolderClosure.depth, Folder.name, Folder.id)
        )
    ).all()
    return [
        {
            "id": folder.id,
            "parent_id": folder.parent_id,
            "name": folder.name,
            "is_root": folder.is_root,
            "status": folder.status,
            "depth": depth,
        }
        for folder, depth in rows
    ]


async def list_documents(
    session: AsyncSession,
    knowledge_base_id: str,
    *,
    folder_id: str | None = None,
) -> list[dict[str, Any]]:
    knowledge_base = await session.get(KnowledgeBase, knowledge_base_id)
    if knowledge_base is None:
        raise KnowledgeBaseNotFoundError()

    statement = (
        select(Document, DocumentVersion)
        .join(
            DocumentVersion,
            and_(
                DocumentVersion.knowledge_base_id == Document.knowledge_base_id,
                DocumentVersion.document_id == Document.id,
                DocumentVersion.version_number == Document.current_version_number,
            ),
        )
        .where(
            Document.knowledge_base_id == knowledge_base_id,
            Document.status == DocumentStatus.ACTIVE.value,
        )
        .order_by(Document.name, Document.id)
    )
    if folder_id is not None:
        statement = statement.where(Document.folder_id == folder_id)
    rows = (await session.execute(statement)).all()
    return [
        {
            "id": document.id,
            "folder_id": document.folder_id,
            "name": document.name,
            "status": document.status,
            "row_version": document.row_version,
            "current_version_number": document.current_version_number,
            "active_version_id": document.active_version_id,
            "is_active_version": document.active_version_id == version.id,
            "version_id": version.id,
            "original_filename": version.original_filename,
            "file_extension": version.file_extension,
            "content_type": version.content_type,
            "size_bytes": version.size_bytes,
            "sha256": version.sha256,
            "ingestion_status": version.ingestion_status,
            "indexing_status": version.indexing_status,
            "parser_tool": version.parser_tool,
            "chunk_schema_version": version.chunk_schema_version,
            "chunk_count": version.chunk_count,
            "chunked_at": version.chunked_at,
            "embedding_provider": version.embedding_provider,
            "embedding_model": version.embedding_model,
            "embedding_dimension": version.embedding_dimension,
            "index_revision": version.index_revision,
            "indexed_point_count": version.indexed_point_count,
            "indexed_at": version.indexed_at,
            "pending_ocr_count": version.pending_ocr_count,
            "completed_ocr_count": version.completed_ocr_count,
            "ocr_provider": version.ocr_provider,
            "error_message": version.error_message,
            "index_error_message": version.index_error_message,
            "created_at": document.created_at,
            "updated_at": document.updated_at,
        }
        for document, version in rows
    ]


async def list_document_versions(
    session: AsyncSession,
    knowledge_base_id: str,
    document_id: str,
) -> list[dict[str, Any]]:
    document = await session.scalar(
        select(Document).where(
            Document.knowledge_base_id == knowledge_base_id,
            Document.id == document_id,
            Document.status == DocumentStatus.ACTIVE.value,
        )
    )
    if document is None:
        return []
    versions = (
        await session.scalars(
            select(DocumentVersion)
            .where(
                DocumentVersion.knowledge_base_id == knowledge_base_id,
                DocumentVersion.document_id == document_id,
            )
            .order_by(DocumentVersion.version_number.desc())
        )
    ).all()
    return [
        {
            "id": version.id,
            "version_number": version.version_number,
            "is_active": document.active_version_id == version.id,
            "original_filename": version.original_filename,
            "content_type": version.content_type,
            "size_bytes": version.size_bytes,
            "sha256": version.sha256,
            "ingestion_status": version.ingestion_status,
            "indexing_status": version.indexing_status,
            "parser_tool": version.parser_tool,
            "chunk_count": version.chunk_count,
            "indexed_point_count": version.indexed_point_count,
            "pending_ocr_count": version.pending_ocr_count,
            "completed_ocr_count": version.completed_ocr_count,
            "error_message": version.error_message,
            "index_error_message": version.index_error_message,
            "created_by": version.created_by,
            "created_at": version.created_at,
            "indexed_at": version.indexed_at,
        }
        for version in versions
    ]


async def list_ingestion_jobs(
    session: AsyncSession,
    *,
    knowledge_base_id: str | None = None,
    document_id: str | None = None,
    status: str | None = None,
    job_type: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    statement = select(IngestionJob).order_by(
        IngestionJob.created_at.desc(),
        IngestionJob.id.desc(),
    )
    if knowledge_base_id:
        statement = statement.where(
            IngestionJob.knowledge_base_id == knowledge_base_id
        )
    if document_id:
        statement = statement.where(IngestionJob.document_id == document_id)
    if status:
        statement = statement.where(IngestionJob.status == status)
    if job_type:
        statement = statement.where(IngestionJob.job_type == job_type)
    jobs = (await session.scalars(statement.limit(limit).offset(offset))).all()
    return [serialize_ingestion_job(job) for job in jobs]


async def get_ingestion_job(
    session: AsyncSession,
    job_id: str,
) -> dict[str, Any] | None:
    job = await session.get(IngestionJob, job_id)
    return serialize_ingestion_job(job) if job is not None else None


def serialize_ingestion_job(job: IngestionJob) -> dict[str, Any]:
    return {
        "id": job.id,
        "knowledge_base_id": job.knowledge_base_id,
        "document_id": job.document_id,
        "document_version_id": job.document_version_id,
        "job_type": job.job_type,
        "status": job.status,
        "attempt_count": job.attempt_count,
        "max_attempts": job.max_attempts,
        "available_at": job.available_at,
        "claimed_by": job.claimed_by,
        "lease_expires_at": job.lease_expires_at,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "last_error": job.last_error,
        "row_version": job.row_version,
        "created_at": job.created_at,
        "updated_at": job.updated_at,
    }


async def list_change_events(
    session: AsyncSession,
    *,
    source: str | None = None,
    entity_key: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    statement = select(ChangeEvent).order_by(
        ChangeEvent.created_at.desc(),
        ChangeEvent.id.desc(),
    )
    if source:
        statement = statement.where(ChangeEvent.source == source)
    if entity_key:
        statement = statement.where(ChangeEvent.entity_key == entity_key)
    events = (await session.scalars(statement.limit(limit).offset(offset))).all()
    return [
        {
            "id": event.id,
            "source": event.source,
            "event_id": event.event_id,
            "entity_type": event.entity_type,
            "entity_key": event.entity_key,
            "event_type": event.event_type,
            "sequence_number": event.sequence_number,
            "payload_sha256": event.payload_sha256,
            "status": event.status,
            "occurred_at": event.occurred_at,
            "created_at": event.created_at,
        }
        for event in events
    ]


async def list_users(session: AsyncSession) -> list[dict[str, Any]]:
    users = (
        await session.scalars(
            select(KnowledgeUser).order_by(KnowledgeUser.username, KnowledgeUser.id)
        )
    ).all()
    return [
        {
            "id": user.id,
            "username": user.username,
            "display_name": user.display_name,
            "status": user.status,
        }
        for user in users
    ]


async def list_groups(session: AsyncSession) -> list[dict[str, Any]]:
    groups = (
        await session.scalars(select(UserGroup).order_by(UserGroup.name, UserGroup.id))
    ).all()
    membership_rows = (await session.execute(select(GroupMember))).all()
    member_ids: dict[str, list[str]] = defaultdict(list)
    for (membership,) in membership_rows:
        member_ids[membership.group_id].append(membership.user_id)
    return [
        {
            "id": group.id,
            "name": group.name,
            "description": group.description,
            "status": group.status,
            "member_ids": sorted(member_ids[group.id]),
        }
        for group in groups
    ]


async def list_grants(
    session: AsyncSession,
    knowledge_base_id: str,
) -> list[dict[str, Any]]:
    user_grants = (
        await session.scalars(
            select(FolderUserGrant)
            .where(FolderUserGrant.knowledge_base_id == knowledge_base_id)
            .order_by(FolderUserGrant.folder_id, FolderUserGrant.user_id)
        )
    ).all()
    group_grants = (
        await session.scalars(
            select(FolderGroupGrant)
            .where(FolderGroupGrant.knowledge_base_id == knowledge_base_id)
            .order_by(FolderGroupGrant.folder_id, FolderGroupGrant.group_id)
        )
    ).all()
    return [
        {
            "principal_type": "USER",
            "principal_id": grant.user_id,
            "folder_id": grant.folder_id,
            "granted_by": grant.granted_by,
        }
        for grant in user_grants
    ] + [
        {
            "principal_type": "GROUP",
            "principal_id": grant.group_id,
            "folder_id": grant.folder_id,
            "granted_by": grant.granted_by,
        }
        for grant in group_grants
    ]


async def list_audit_logs(
    session: AsyncSession,
    *,
    user_id: str | None = None,
    decision: str | None = None,
    request_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    statement = select(AuditLog).order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
    if user_id:
        statement = statement.where(AuditLog.user_id == user_id)
    if decision:
        statement = statement.where(AuditLog.decision == decision)
    if request_id:
        statement = statement.where(AuditLog.request_id == request_id)
    items = (
        await session.scalars(statement.limit(limit).offset(offset))
    ).all()
    return [serialize_audit_log(item) for item in items]


async def get_audit_log(session: AsyncSession, audit_id: str) -> dict[str, Any] | None:
    item = await session.get(AuditLog, audit_id)
    return serialize_audit_log(item) if item is not None else None


def serialize_audit_log(item: AuditLog) -> dict[str, Any]:
    return {
        "id": item.id,
        "request_id": item.request_id,
        "action": item.action,
        "actor_type": item.actor_type,
        "user_id": item.user_id,
        "knowledge_base_id": item.knowledge_base_id,
        "demo_session_id": item.demo_session_id,
        "question_sha256": item.question_sha256,
        "route_folder_ids": item.route_folder_ids or [],
        "tool_calls": item.tool_calls or [],
        "referenced_document_ids": item.referenced_document_ids or [],
        "permission_version": item.permission_version,
        "decision": item.decision,
        "latency_ms": item.latency_ms,
        "detail": item.detail or {},
        "error_code": item.error_code,
        "security_summary": item.security_summary,
        "created_at": item.created_at,
    }
