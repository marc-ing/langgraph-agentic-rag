from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from app.core.database import Database
from app.core.errors import DomainError
from app.modules.agent.gateway import ToolCall, ToolGateway
from app.modules.agent.routing import KnowledgeScopeRouter, ScopeDescriptor, ScopeRoute
from app.modules.knowledge.models import Folder, FolderStatus
from app.modules.permission.service import AuthorizationContext, build_authorization_context
from app.modules.retrieval.llm import AnswerEvidence, LlmProvider
from app.modules.retrieval.service import (
    PermissionAwareRetrievalService,
    RetrievalResult,
    RetrievedChunk,
)


SAFE_REFUSAL = "根据当前可访问资料，无法确定。"


class AgentUnavailableError(DomainError):
    code = "AGENT_UNAVAILABLE"


class PermissionChangedDuringAnswerError(DomainError):
    code = "PERMISSION_CHANGED"


@dataclass(frozen=True)
class AgentToolTrace:
    name: str
    status: str
    result_count: int | None = None


@dataclass(frozen=True)
class AgentAnswer:
    knowledge_base_id: str
    user_id: str
    question: str
    answer: str
    refused: bool
    permission_version: int
    routed_scopes: tuple[ScopeDescriptor, ...]
    evidence: tuple[RetrievedChunk, ...]
    tool_trace: tuple[AgentToolTrace, ...]
    llm_model: str | None
    retrieval_mode: str | None


class AgenticRagService:
    def __init__(
        self,
        *,
        database: Database,
        retrieval_service: PermissionAwareRetrievalService,
        llm_provider: LlmProvider | None,
        max_steps: int,
        route_max_scopes: int,
        max_evidence: int,
        sparse_hash_space: int,
    ) -> None:
        if max_steps < 3 or max_evidence <= 0:
            raise ValueError("Agent requires at least three steps and positive evidence")
        self._database = database
        self._retrieval = retrieval_service
        self._llm = llm_provider
        self._max_steps = max_steps
        self._max_evidence = max_evidence
        self._router = KnowledgeScopeRouter(
            max_scopes=route_max_scopes,
            hash_space=sparse_hash_space,
        )

    async def answer(
        self,
        *,
        knowledge_base_id: str,
        user_id: str,
        question: str,
    ) -> AgentAnswer:
        normalized_question = question.strip()
        if not normalized_question or len(normalized_question) > 4_000:
            from app.modules.retrieval.service import InvalidRetrievalQueryError

            raise InvalidRetrievalQueryError()
        context, scopes = await self._allowed_scope_catalog(
            knowledge_base_id=knowledge_base_id,
            user_id=user_id,
        )
        trace: list[AgentToolTrace] = []
        step_count = 0

        async def route_tool(*, arguments, authorization_context):
            nonlocal step_count
            step_count += 1
            self._check_budget(step_count)
            return self._router.route(
                question=str(arguments.get("question", "")),
                allowed_scopes=scopes,
            )

        async def search_tool(*, arguments, authorization_context):
            nonlocal step_count
            step_count += 1
            self._check_budget(step_count)
            requested = tuple(str(item) for item in arguments.get("folder_ids", ()))
            trusted_allowed = set(authorization_context.allowed_folder_ids)
            routed_ids = tuple(item for item in requested if item in trusted_allowed)
            return await self._retrieval.search(
                knowledge_base_id=authorization_context.knowledge_base_id,
                user_id=authorization_context.user_id,
                query=str(arguments.get("query", "")),
                limit=self._max_evidence,
                routed_folder_ids=routed_ids,
            )

        async def verify_tool(*, arguments, authorization_context):
            nonlocal step_count
            step_count += 1
            self._check_budget(step_count)
            result = arguments.get("retrieval_result")
            if not isinstance(result, RetrievalResult):
                raise AgentUnavailableError("Evidence verification input is invalid")
            # RetrievalResult is produced only after Qdrant filtering and MySQL
            # validation. Rechecking the permission version closes the tool boundary.
            latest = await self._authorization_context(
                knowledge_base_id=authorization_context.knowledge_base_id,
                user_id=authorization_context.user_id,
            )
            if latest.permission_version != result.permission_version:
                raise PermissionChangedDuringAnswerError()
            return result

        gateway = ToolGateway(
            {
                "route_knowledge_scopes": route_tool,
                "hybrid_search": search_tool,
                "verify_evidence": verify_tool,
            }
        )
        route: ScopeRoute = await gateway.execute(
            ToolCall("route_knowledge_scopes", {"question": normalized_question}),
            trusted_context=context,
        )
        trace.append(
            AgentToolTrace("route_knowledge_scopes", "ok", len(route.selected))
        )
        if not route.selected:
            return self._refusal(
                knowledge_base_id,
                user_id,
                normalized_question,
                context,
                route,
                trace,
            )

        retrieval: RetrievalResult = await gateway.execute(
            ToolCall(
                "hybrid_search",
                {
                    "query": normalized_question,
                    "folder_ids": [scope.folder_id for scope in route.selected],
                },
            ),
            trusted_context=context,
        )
        trace.append(AgentToolTrace("hybrid_search", "ok", len(retrieval.chunks)))
        verified: RetrievalResult = await gateway.execute(
            ToolCall("verify_evidence", {"retrieval_result": retrieval}),
            trusted_context=context,
        )
        trace.append(AgentToolTrace("verify_evidence", "ok", len(verified.chunks)))
        if not verified.chunks:
            return self._refusal(
                knowledge_base_id,
                user_id,
                normalized_question,
                context,
                route,
                trace,
                retrieval_mode=verified.retrieval_mode,
            )
        if self._llm is None:
            raise AgentUnavailableError("LLM provider is not configured")

        evidence = tuple(
            AnswerEvidence(
                ordinal=index,
                document_name=chunk.document_name,
                version_number=chunk.version_number,
                location_label=self.location_label(chunk),
                text=chunk.text,
            )
            for index, chunk in enumerate(verified.chunks, start=1)
        )
        answer = await self._llm.generate_answer(
            question=normalized_question,
            evidence=evidence,
        )
        final_context = await self._authorization_context(
            knowledge_base_id=knowledge_base_id,
            user_id=user_id,
        )
        if final_context.permission_version != verified.permission_version:
            raise PermissionChangedDuringAnswerError()
        return AgentAnswer(
            knowledge_base_id=knowledge_base_id,
            user_id=user_id,
            question=normalized_question,
            answer=answer,
            refused=False,
            permission_version=final_context.permission_version,
            routed_scopes=route.selected,
            evidence=verified.chunks,
            tool_trace=tuple(trace),
            llm_model=self._llm.model,
            retrieval_mode=verified.retrieval_mode,
        )

    def _check_budget(self, step_count: int) -> None:
        if step_count > self._max_steps:
            raise AgentUnavailableError("Agent step budget exceeded")

    async def _allowed_scope_catalog(
        self,
        *,
        knowledge_base_id: str,
        user_id: str,
    ) -> tuple[AuthorizationContext, tuple[ScopeDescriptor, ...]]:
        async with self._database.session() as session:
            context = await build_authorization_context(
                session,
                knowledge_base_id=knowledge_base_id,
                user_id=user_id,
            )
            if not context.allowed_folder_ids:
                return context, ()
            folders = (
                await session.scalars(
                    select(Folder)
                    .where(
                        Folder.knowledge_base_id == knowledge_base_id,
                        Folder.id.in_(context.allowed_folder_ids),
                        Folder.status == FolderStatus.ACTIVE.value,
                    )
                    .order_by(Folder.name, Folder.id)
                )
            ).all()
        return context, tuple(
            ScopeDescriptor(folder_id=folder.id, name=folder.name)
            for folder in folders
        )

    async def _authorization_context(
        self,
        *,
        knowledge_base_id: str,
        user_id: str,
    ) -> AuthorizationContext:
        async with self._database.session() as session:
            return await build_authorization_context(
                session,
                knowledge_base_id=knowledge_base_id,
                user_id=user_id,
            )

    @staticmethod
    def _refusal(
        knowledge_base_id: str,
        user_id: str,
        question: str,
        context: AuthorizationContext,
        route: ScopeRoute,
        trace: list[AgentToolTrace],
        *,
        retrieval_mode: str | None = None,
    ) -> AgentAnswer:
        return AgentAnswer(
            knowledge_base_id=knowledge_base_id,
            user_id=user_id,
            question=question,
            answer=SAFE_REFUSAL,
            refused=True,
            permission_version=context.permission_version,
            routed_scopes=route.selected,
            evidence=(),
            tool_trace=tuple(trace),
            llm_model=None,
            retrieval_mode=retrieval_mode,
        )

    @staticmethod
    def location(chunk: RetrievedChunk) -> dict[str, Any]:
        source = chunk.source_refs[0].get("source", {}) if chunk.source_refs else {}
        return {
            "page_number": source.get("page_number"),
            "line_start": source.get("line_start"),
            "line_end": source.get("line_end"),
            "bbox": source.get("bbox"),
            "heading_path": list(chunk.heading_path),
        }

    @classmethod
    def location_label(cls, chunk: RetrievedChunk) -> str:
        location = cls.location(chunk)
        parts = []
        if location["page_number"]:
            parts.append(f"第 {location['page_number']} 页")
        if location["line_start"]:
            end = location["line_end"] or location["line_start"]
            parts.append(f"第 {location['line_start']}-{end} 行")
        if chunk.heading_path:
            parts.append(" / ".join(chunk.heading_path))
        return " · ".join(parts) or "正文"
