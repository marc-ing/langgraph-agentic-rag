from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from app.core.errors import DomainError
from app.modules.permission.service import AuthorizationContext


READ_ONLY_TOOL_ALLOWLIST = frozenset(
    {"route_knowledge_scopes", "hybrid_search", "verify_evidence"}
)
FORBIDDEN_ARGUMENT_FIELDS = frozenset(
    {
        "user_id",
        "group_ids",
        "allowed_folder_ids",
        "allowed_scope_ids",
        "permission_version",
        "tenant_id",
        "auth_context",
    }
)


class ToolDeniedError(DomainError):
    code = "AGENT_TOOL_DENIED"


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: Mapping[str, Any]


ToolHandler = Callable[..., Awaitable[Any]]


class ToolGateway:
    def __init__(self, handlers: Mapping[str, ToolHandler]) -> None:
        unexpected = set(handlers) - READ_ONLY_TOOL_ALLOWLIST
        if unexpected:
            raise ValueError(f"Tool registry contains non-allowlisted tools: {unexpected}")
        self._handlers = dict(handlers)

    async def execute(
        self,
        call: ToolCall,
        *,
        trusted_context: AuthorizationContext,
    ) -> Any:
        if call.name not in READ_ONLY_TOOL_ALLOWLIST or call.name not in self._handlers:
            raise ToolDeniedError("Agent attempted to call a non-allowlisted tool")
        safe_arguments = self._sanitize(dict(call.arguments))
        return await self._handlers[call.name](
            arguments=safe_arguments,
            authorization_context=trusted_context,
        )

    @classmethod
    def _sanitize(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: cls._sanitize(item)
                for key, item in value.items()
                if key not in FORBIDDEN_ARGUMENT_FIELDS
            }
        if isinstance(value, list):
            return [cls._sanitize(item) for item in value]
        if isinstance(value, tuple):
            return tuple(cls._sanitize(item) for item in value)
        return value
