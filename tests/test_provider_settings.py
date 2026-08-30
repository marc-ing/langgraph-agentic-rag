import asyncio

import pytest

from app.core.config import Settings
from app.core.http_json import JsonHttpError, JsonHttpResponse
from app.modules.provider_config.schemas import (
    ProviderConnectionTestRequest,
    ProviderSettingsUpdate,
)
from app.modules.provider_config.service import (
    ProviderSecretCipher,
    ProviderSettingsEncryptionError,
    probe_provider_connection,
    settings_from_environment,
)


class FakeSession:
    async def scalar(self, _statement):
        return None


class FakeConnectionHttpClient:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.requests = []

    async def request(self, **kwargs):
        self.requests.append(kwargs)
        if self.fail:
            raise JsonHttpError("HTTP service returned 404", status_code=404)
        body = kwargs["json_body"]
        if "dimensions" in body:
            response = {"data": [{"index": 0, "embedding": [0.1, 0.2, 0.3]}]}
        elif "documents" in body:
            response = {"results": [{"index": 0, "relevance_score": 0.9}]}
        else:
            response = {"choices": [{"message": {"content": "连接测试成功。[1]"}}]}
        return JsonHttpResponse(status_code=200, body=response)


def test_provider_secret_cipher_encrypts_and_rejects_wrong_key():
    cipher = ProviderSecretCipher("provider-settings-test-key-that-is-long-enough")
    encrypted = cipher.encrypt("sk-sensitive-value")

    assert encrypted is not None
    assert "sk-sensitive-value" not in encrypted
    assert cipher.decrypt(encrypted) == "sk-sensitive-value"

    wrong = ProviderSecretCipher("another-provider-settings-key-long-enough")
    with pytest.raises(ProviderSettingsEncryptionError):
        wrong.decrypt(encrypted)


def test_provider_update_requires_endpoint_and_model_when_enabled():
    with pytest.raises(ValueError, match="Embedding endpoint"):
        ProviderSettingsUpdate.model_validate(
            {
                "embedding": {"provider": "http", "model": "embed-a"},
                "rerank": {"provider": "disabled"},
                "llm": {"provider": "disabled"},
            }
        )


def test_environment_settings_are_the_initial_database_form_values():
    settings = Settings(
        _env_file=None,
        qdrant_enabled=True,
        embedding_provider="http",
        embedding_endpoint="https://models.example/v1/embeddings",
        embedding_api_key="embedding-secret",
        embedding_model="embed-a",
        embedding_dimension=768,
        llm_provider="http",
        llm_endpoint="https://models.example/v1/chat/completions",
        llm_api_key="llm-secret",
        llm_model="chat-a",
    )

    resolved = settings_from_environment(settings)
    public = resolved.public_dict()

    assert resolved.source == "environment"
    assert resolved.configuration_version == 0
    assert resolved.embedding.api_key == "embedding-secret"
    assert public["embedding"]["api_key_configured"] is True
    assert "embedding-secret" not in repr(public)
    assert public["llm"]["model"] == "chat-a"


def test_provider_connection_test_uses_saved_keys_without_exposing_them():
    async def scenario() -> None:
        settings = Settings(
            _env_file=None,
            embedding_api_key="embedding-secret",
            rerank_api_key="rerank-secret",
            llm_api_key="llm-secret",
        )
        cipher = ProviderSecretCipher("provider-settings-test-key-that-is-long-enough")
        cases = (
            ("embedding", "https://models.example/v1/embeddings", "embed-a", 3),
            ("rerank", "https://models.example/v1/rerank", "rerank-a", None),
            ("llm", "https://models.example/v1/chat/completions", "chat-a", None),
        )
        for kind, endpoint, model, dimension in cases:
            client = FakeConnectionHttpClient()
            result = await probe_provider_connection(
                FakeSession(),
                settings=settings,
                cipher=cipher,
                payload=ProviderConnectionTestRequest(
                    provider_kind=kind,
                    endpoint=endpoint,
                    model=model,
                    dimension=dimension,
                ),
                http_client=client,
            )
            public = result.public_dict()
            assert public["ok"] is True
            assert "secret" not in repr(public)
            assert client.requests[0]["headers"] == {
                "Authorization": f"Bearer {kind}-secret"
            }

    asyncio.run(scenario())


def test_provider_connection_test_explains_incomplete_endpoint_path():
    async def scenario() -> None:
        settings = Settings(_env_file=None)
        result = await probe_provider_connection(
            FakeSession(),
            settings=settings,
            cipher=ProviderSecretCipher(
                "provider-settings-test-key-that-is-long-enough"
            ),
            payload=ProviderConnectionTestRequest(
                provider_kind="llm",
                endpoint="https://models.example/v1",
                model="chat-a",
            ),
            http_client=FakeConnectionHttpClient(fail=True),
        )

        assert result.ok is False
        assert "HTTP 404" in result.message
        assert "完整接口路径" in result.message

    asyncio.run(scenario())
