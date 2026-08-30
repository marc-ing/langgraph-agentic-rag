import hashlib
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, select

from app.core.database import Database
from app.core.errors import DomainError
from app.core.models import new_uuid
from app.modules.agent.service import AgentAnswer, AgenticRagService
from app.modules.demo.models import (
    AuditDecision,
    AuditLog,
    Citation,
    DemoSession,
    DemoSessionStatus,
)
from app.modules.document.models import (
    Document,
    DocumentStatus,
    DocumentVersion,
    IngestionStatus,
    IndexingStatus,
)
from app.modules.identity.models import KnowledgeUser, UserStatus
from app.modules.knowledge.models import Folder, FolderStatus, KnowledgeBase, KnowledgeBaseStatus
from app.modules.permission.service import AuthorizationContext, build_authorization_context


class ResourceNotFoundError(DomainError):
    code = "RESOURCE_NOT_FOUND"


class DemoSessionUnavailableError(DomainError):
    code = "DEMO_SESSION_UNAVAILABLE"


@dataclass(frozen=True)
class DemoSessionView:
    session_id: str
    knowledge_base_id: str
    knowledge_base_name: str
    user_id: str
    user_display_name: str
    permission_version: int
    expires_at: datetime


@dataclass(frozen=True)
class CitationView:
    citation_id: str
    label: str
    document_id: str
    document_name: str
    version_number: int
    location: dict[str, Any]


@dataclass(frozen=True)
class CitationContent:
    citation: CitationView
    content_type: str
    filename: str
    storage_object_key: str
    size_bytes: int


@dataclass(frozen=True)
class DemoAnswerResult:
    message_id: str
    answer: AgentAnswer
    citations: tuple[CitationView, ...]
    latency_ms: int


def utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class DemoService:
    def __init__(
        self,
        *,
        database: Database,
        agent_service: AgenticRagService | None,
        agent_service_resolver: Callable[
            [], Awaitable[AgenticRagService | None]
        ] | None = None,
        session_ttl_seconds: int,
        citation_ttl_seconds: int,
    ) -> None:
        self._database = database
        self._agent = agent_service
        self._agent_resolver = agent_service_resolver
        self._session_ttl = timedelta(seconds=session_ttl_seconds)
        self._citation_ttl = timedelta(seconds=citation_ttl_seconds)

    async def list_users(self) -> list[dict[str, str]]:
        async with self._database.session() as session:
            users = (
                await session.scalars(
                    select(KnowledgeUser)
                    .where(KnowledgeUser.status == UserStatus.ACTIVE.value)
                    .order_by(KnowledgeUser.display_name, KnowledgeUser.id)
                )
            ).all()
        return [{"id": user.id, "display_name": user.display_name} for user in users]

    async def list_knowledge_bases(self) -> list[dict[str, str]]:
        async with self._database.session() as session:
            knowledge_bases = (
                await session.scalars(
                    select(KnowledgeBase)
                    .where(KnowledgeBase.status == KnowledgeBaseStatus.ACTIVE.value)
                    .order_by(KnowledgeBase.name, KnowledgeBase.id)
                )
            ).all()
        return [{"id": item.id, "name": item.name} for item in knowledge_bases]

    async def create_session(
        self,
        *,
        knowledge_base_id: str,
        user_id: str,
    ) -> DemoSessionView:
        now = utcnow_naive()
        async with self._database.session() as session:
            user = await session.get(KnowledgeUser, user_id)
            knowledge_base = await session.get(KnowledgeBase, knowledge_base_id)
            if (
                user is None
                or user.status != UserStatus.ACTIVE.value
                or knowledge_base is None
                or knowledge_base.status != KnowledgeBaseStatus.ACTIVE.value
            ):
                raise ResourceNotFoundError()
            try:
                context = await build_authorization_context(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    user_id=user_id,
                )
            except DomainError as exc:
                raise ResourceNotFoundError() from exc
            demo_session = DemoSession(
                knowledge_base_id=knowledge_base_id,
                user_id=user_id,
                permission_version_at_creation=context.permission_version,
                expires_at=now + self._session_ttl,
            )
            session.add(demo_session)
            await session.flush()
            return DemoSessionView(
                session_id=demo_session.id,
                knowledge_base_id=knowledge_base.id,
                knowledge_base_name=knowledge_base.name,
                user_id=user.id,
                user_display_name=user.display_name,
                permission_version=context.permission_version,
                expires_at=demo_session.expires_at,
            )

    async def close_session(self, *, session_id: str) -> bool:
        async with self._database.session() as session:
            demo_session = await session.scalar(
                select(DemoSession).where(DemoSession.id == session_id).with_for_update()
            )
            if demo_session is None:
                raise ResourceNotFoundError()
            if demo_session.status == DemoSessionStatus.CLOSED.value:
                return False
            demo_session.status = DemoSessionStatus.CLOSED.value
            demo_session.closed_at = utcnow_naive()
            await session.flush()
            return True

    async def visible_folders(self, *, session_id: str) -> dict[str, Any]:
        demo_session, _, _, context = await self._active_session_context(session_id)
        async with self._database.session() as session:
            if context.allowed_folder_ids:
                folders = (
                    await session.scalars(
                        select(Folder)
                        .where(
                            Folder.knowledge_base_id == demo_session.knowledge_base_id,
                            Folder.id.in_(context.allowed_folder_ids),
                            Folder.status == FolderStatus.ACTIVE.value,
                        )
                        .order_by(Folder.name, Folder.id)
                    )
                ).all()
            else:
                folders = []
        return {
            "permission_version": context.permission_version,
            "items": [{"id": folder.id, "name": folder.name} for folder in folders],
        }

    async def answer(
        self,
        *,
        session_id: str,
        question: str,
        request_id: str,
    ) -> DemoAnswerResult:
        started = time.perf_counter()
        demo_session, _, _, _ = await self._active_session_context(session_id)
        agent = (
            await self._agent_resolver()
            if self._agent_resolver is not None
            else self._agent
        )
        if agent is None:
            await self._record_failure(
                request_id=request_id,
                demo_session=demo_session,
                question=question,
                error_code="AGENT_UNAVAILABLE",
            )
            from app.modules.agent.service import AgentUnavailableError

            raise AgentUnavailableError()
        try:
            answer = await agent.answer(
                knowledge_base_id=demo_session.knowledge_base_id,
                user_id=demo_session.user_id,
                question=question,
            )
            latency_ms = round((time.perf_counter() - started) * 1000)
            message_id = new_uuid()
            citations = await self._persist_answer(
                request_id=request_id,
                demo_session_id=session_id,
                message_id=message_id,
                answer=answer,
                latency_ms=latency_ms,
                agent=agent,
            )
            return DemoAnswerResult(message_id, answer, citations, latency_ms)
        except Exception as exc:
            await self._record_failure(
                request_id=request_id,
                demo_session=demo_session,
                question=question,
                error_code=getattr(exc, "code", type(exc).__name__)[:64],
            )
            raise

    async def assert_permission_version(
        self,
        *,
        session_id: str,
        expected_permission_version: int,
    ) -> None:
        _, _, _, context = await self._active_session_context(session_id)
        if context.permission_version != expected_permission_version:
            from app.modules.agent.service import PermissionChangedDuringAnswerError

            raise PermissionChangedDuringAnswerError()

    async def citation(
        self,
        *,
        session_id: str,
        citation_id: str,
    ) -> CitationView:
        _, view, _ = await self._authorized_citation(
            session_id=session_id,
            citation_id=citation_id,
        )
        return view

    async def citation_content(
        self,
        *,
        session_id: str,
        citation_id: str,
    ) -> CitationContent:
        _, view, version = await self._authorized_citation(
            session_id=session_id,
            citation_id=citation_id,
        )
        return CitationContent(
            citation=view,
            content_type=version.content_type,
            filename=version.original_filename,
            storage_object_key=version.storage_object_key,
            size_bytes=version.size_bytes,
        )

    async def _persist_answer(
        self,
        *,
        request_id: str,
        demo_session_id: str,
        message_id: str,
        answer: AgentAnswer,
        latency_ms: int,
        agent: AgenticRagService,
    ) -> tuple[CitationView, ...]:
        now = utcnow_naive()
        async with self._database.session() as session:
            demo_session = await self._load_active_session(session, demo_session_id, lock=True)
            context = await build_authorization_context(
                session,
                knowledge_base_id=demo_session.knowledge_base_id,
                user_id=demo_session.user_id,
            )
            if context.permission_version != answer.permission_version:
                from app.modules.agent.service import PermissionChangedDuringAnswerError

                raise PermissionChangedDuringAnswerError()
            citations: list[Citation] = []
            views: list[CitationView] = []
            if not answer.refused:
                for chunk in answer.evidence:
                    if chunk.folder_scope_id not in context.allowed_folder_ids:
                        from app.modules.agent.service import PermissionChangedDuringAnswerError

                        raise PermissionChangedDuringAnswerError()
                    location = agent.location(chunk)
                    label = (
                        f"{chunk.document_name} · v{chunk.version_number} · "
                        f"{agent.location_label(chunk)}"
                    )
                    citation = Citation(
                        demo_session_id=demo_session.id,
                        message_id=message_id,
                        user_id=demo_session.user_id,
                        knowledge_base_id=demo_session.knowledge_base_id,
                        folder_scope_id=chunk.folder_scope_id,
                        document_id=chunk.document_id,
                        document_version_id=chunk.document_version_id,
                        chunk_id=chunk.chunk_id,
                        label=label,
                        location=location,
                        created_permission_version=context.permission_version,
                        expires_at=min(
                            demo_session.expires_at,
                            now + self._citation_ttl,
                        ),
                    )
                    session.add(citation)
                    citations.append(citation)
                await session.flush()
                views = [
                    CitationView(
                        citation_id=item.id,
                        label=item.label,
                        document_id=item.document_id,
                        document_name=chunk.document_name,
                        version_number=chunk.version_number,
                        location=item.location,
                    )
                    for item, chunk in zip(citations, answer.evidence, strict=True)
                ]
            session.add(
                AuditLog(
                    request_id=request_id,
                    action="DEMO_QUESTION",
                    actor_type="DEMO_USER",
                    user_id=demo_session.user_id,
                    knowledge_base_id=demo_session.knowledge_base_id,
                    demo_session_id=demo_session.id,
                    question_sha256=hashlib.sha256(
                        answer.question.encode("utf-8")
                    ).hexdigest(),
                    route_folder_ids=[item.folder_id for item in answer.routed_scopes],
                    tool_calls=[
                        {
                            "name": item.name,
                            "status": item.status,
                            "result_count": item.result_count,
                        }
                        for item in answer.tool_trace
                    ],
                    referenced_document_ids=sorted(
                        {item.document_id for item in answer.evidence}
                    ),
                    permission_version=context.permission_version,
                    decision=(
                        AuditDecision.REFUSED.value
                        if answer.refused
                        else AuditDecision.ANSWERED.value
                    ),
                    latency_ms=latency_ms,
                    detail={
                        "retrieval_mode": answer.retrieval_mode,
                        "llm_model": answer.llm_model,
                        "evidence_count": len(answer.evidence),
                    },
                    security_summary=(
                        "No evidence disclosed"
                        if answer.refused
                        else "All evidence passed Qdrant scope filter and MySQL validation"
                    ),
                )
            )
            return tuple(views)

    async def _authorized_citation(
        self,
        *,
        session_id: str,
        citation_id: str,
    ) -> tuple[Citation, CitationView, DocumentVersion]:
        now = utcnow_naive()
        async with self._database.session() as session:
            row = (
                await session.execute(
                    select(Citation, Document, DocumentVersion)
                    .join(
                        Document,
                        and_(
                            Document.knowledge_base_id == Citation.knowledge_base_id,
                            Document.id == Citation.document_id,
                        ),
                    )
                    .join(
                        DocumentVersion,
                        and_(
                            DocumentVersion.knowledge_base_id
                            == Citation.knowledge_base_id,
                            DocumentVersion.document_id == Citation.document_id,
                            DocumentVersion.id == Citation.document_version_id,
                        ),
                    )
                    .where(
                        Citation.id == citation_id,
                        Citation.demo_session_id == session_id,
                    )
                )
            ).one_or_none()
            if row is None:
                raise ResourceNotFoundError()
            citation, document, version = row
            try:
                demo_session = await self._load_active_session(session, session_id)
                context = await build_authorization_context(
                    session,
                    knowledge_base_id=demo_session.knowledge_base_id,
                    user_id=demo_session.user_id,
                )
            except DomainError as exc:
                raise ResourceNotFoundError() from exc
            if (
                citation.expires_at <= now
                or citation.user_id != demo_session.user_id
                or citation.knowledge_base_id != demo_session.knowledge_base_id
                or citation.folder_scope_id not in context.allowed_folder_ids
                or document.status != DocumentStatus.ACTIVE.value
                or document.folder_id != citation.folder_scope_id
                or document.active_version_id != version.id
                or version.ingestion_status != IngestionStatus.READY.value
                or version.indexing_status != IndexingStatus.READY.value
            ):
                raise ResourceNotFoundError()
            view = CitationView(
                citation_id=citation.id,
                label=citation.label,
                document_id=document.id,
                document_name=document.name,
                version_number=version.version_number,
                location=citation.location,
            )
            return citation, view, version

    async def _active_session_context(
        self,
        session_id: str,
    ) -> tuple[DemoSession, KnowledgeUser, KnowledgeBase, AuthorizationContext]:
        async with self._database.session() as session:
            demo_session = await self._load_active_session(session, session_id)
            user = await session.get(KnowledgeUser, demo_session.user_id)
            knowledge_base = await session.get(
                KnowledgeBase,
                demo_session.knowledge_base_id,
            )
            if (
                user is None
                or user.status != UserStatus.ACTIVE.value
                or knowledge_base is None
                or knowledge_base.status != KnowledgeBaseStatus.ACTIVE.value
            ):
                raise ResourceNotFoundError()
            try:
                context = await build_authorization_context(
                    session,
                    knowledge_base_id=knowledge_base.id,
                    user_id=user.id,
                )
            except DomainError as exc:
                raise ResourceNotFoundError() from exc
            return demo_session, user, knowledge_base, context

    @staticmethod
    async def _load_active_session(
        session,
        session_id: str,
        *,
        lock: bool = False,
    ) -> DemoSession:
        statement = select(DemoSession).where(DemoSession.id == session_id)
        if lock:
            statement = statement.with_for_update()
        demo_session = await session.scalar(statement)
        if (
            demo_session is None
            or demo_session.status != DemoSessionStatus.ACTIVE.value
            or demo_session.expires_at <= utcnow_naive()
        ):
            raise ResourceNotFoundError()
        return demo_session

    async def _record_failure(
        self,
        *,
        request_id: str,
        demo_session: DemoSession,
        question: str,
        error_code: str,
    ) -> None:
        async with self._database.session() as session:
            session.add(
                AuditLog(
                    request_id=request_id,
                    action="DEMO_QUESTION",
                    actor_type="DEMO_USER",
                    user_id=demo_session.user_id,
                    knowledge_base_id=demo_session.knowledge_base_id,
                    demo_session_id=demo_session.id,
                    question_sha256=hashlib.sha256(
                        question.strip().encode("utf-8")
                    ).hexdigest(),
                    decision=AuditDecision.FAILED.value,
                    error_code=error_code,
                    security_summary="No answer or citation was returned",
                )
            )
