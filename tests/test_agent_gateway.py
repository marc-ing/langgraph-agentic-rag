import asyncio

import pytest

from app.modules.agent.gateway import ToolCall, ToolDeniedError, ToolGateway
from app.modules.permission.service import AuthorizationContext


def context() -> AuthorizationContext:
    return AuthorizationContext("kb-1", "user-1", (), ("folder-1",), 7)


def test_tool_gateway_strips_identity_and_acl_arguments_recursively():
    async def scenario() -> None:
        captured = {}

        async def handler(*, arguments, authorization_context):
            captured["arguments"] = arguments
            captured["context"] = authorization_context
            return "ok"

        gateway = ToolGateway({"hybrid_search": handler})
        result = await gateway.execute(
            ToolCall(
                "hybrid_search",
                {
                    "query": "safe",
                    "user_id": "attacker",
                    "nested": {
                        "allowed_scope_ids": ["folder-secret"],
                        "value": 1,
                    },
                },
            ),
            trusted_context=context(),
        )

        assert result == "ok"
        assert captured["arguments"] == {"query": "safe", "nested": {"value": 1}}
        assert captured["context"] == context()

    asyncio.run(scenario())


def test_tool_gateway_denies_unknown_or_mutating_tools():
    async def scenario() -> None:
        gateway = ToolGateway({})
        with pytest.raises(ToolDeniedError):
            await gateway.execute(
                ToolCall("delete_document", {}),
                trusted_context=context(),
            )

    asyncio.run(scenario())
