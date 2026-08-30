import asyncio
import copy
import os
from uuid import uuid4

import httpx2 as httpx
import pytest

from app.core.config import Settings
from app.core.database import Database
from app.main import create_app
from app.modules.provider_config.models import ModelProviderSettings


pytestmark = pytest.mark.integration


def test_admin_can_save_encrypted_provider_settings_without_secret_readback():
    if os.getenv("RAG_RUN_DB_TESTS") != "1":
        pytest.skip("set RAG_RUN_DB_TESTS=1 to run MySQL integration tests")

    async def scenario() -> None:
        suffix = uuid4().hex
        settings = Settings(
            _env_file=None,
            app_env="test",
            admin_username="provider-admin",
            admin_password="provider-password",
            admin_session_secret=f"provider-session-secret-{suffix}",
            qdrant_enabled=True,
        )
        database = Database(settings)
        app = create_app(settings, database=database)
        transport = httpx.ASGITransport(app=app)
        async with database.session() as session:
            existing = await session.get(ModelProviderSettings, 1)
            backup = None
            if existing is not None:
                backup = {
                    column.name: copy.deepcopy(getattr(existing, column.name))
                    for column in ModelProviderSettings.__table__.columns
                }
                # The shared development database may already contain credentials
                # encrypted with the operator's key. Isolate this test from that
                # production-like row, then restore the raw backup in ``finally``.
                await session.delete(existing)

        try:
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                login = await client.post(
                    "/api/v1/auth/login",
                    json={
                        "username": "provider-admin",
                        "password": "provider-password",
                    },
                )
                csrf = login.json()["data"]["csrf_token"]
                headers = {"X-CSRF-Token": csrf}
                initial = await client.get("/api/v1/admin/provider-settings")
                assert initial.status_code == 200
                version = initial.json()["data"]["configuration_version"]
                payload = {
                    "expected_configuration_version": version,
                    "embedding": {
                        "provider": "http",
                        "endpoint": "https://models.example/v1/embeddings",
                        "api_key": "embedding-api-secret",
                        "model": "embed-a",
                        "dimension": 768,
                        "revision": "embed-a-v1",
                        "timeout_seconds": 31,
                    },
                    "rerank": {
                        "provider": "http",
                        "endpoint": "https://models.example/v1/rerank",
                        "api_key": "rerank-api-secret",
                        "model": "rerank-a",
                        "timeout_seconds": 21,
                        "max_candidates": 40,
                    },
                    "llm": {
                        "provider": "http",
                        "endpoint": "https://models.example/v1/chat/completions",
                        "api_key": "llm-api-secret",
                        "model": "chat-a",
                        "timeout_seconds": 61,
                        "max_output_tokens": 1300,
                        "temperature": 0.2,
                    },
                }
                saved = await client.put(
                    "/api/v1/admin/provider-settings",
                    headers=headers,
                    json=payload,
                )
                assert saved.status_code == 200
                data = saved.json()["data"]
                assert data["source"] == "database"
                assert data["configuration_version"] == version + 1
                assert data["embedding"]["api_key_configured"] is True
                assert data["llm"]["model"] == "chat-a"
                assert "api-secret" not in repr(data)

                runtime = await app.state.provider_runtime.providers()
                assert runtime.embedding is not None
                assert runtime.embedding.descriptor.model == "embed-a"
                assert runtime.embedding.descriptor.dimension == 768
                assert runtime.rerank is not None
                assert runtime.rerank.model == "rerank-a"
                assert runtime.llm is not None
                assert runtime.llm.model == "chat-a"

                payload["expected_configuration_version"] = data[
                    "configuration_version"
                ]
                payload["embedding"]["api_key"] = None
                payload["rerank"]["api_key"] = None
                payload["llm"]["api_key"] = None
                retained = await client.put(
                    "/api/v1/admin/provider-settings",
                    headers=headers,
                    json=payload,
                )
                assert retained.status_code == 200
                assert retained.json()["data"]["llm"]["api_key_configured"] is True

                conflict = await client.put(
                    "/api/v1/admin/provider-settings",
                    headers=headers,
                    json={**payload, "expected_configuration_version": version},
                )
                assert conflict.status_code == 409
                assert conflict.json()["error"]["code"] == (
                    "PROVIDER_SETTINGS_VERSION_CONFLICT"
                )

            async with database.session() as session:
                row = await session.get(ModelProviderSettings, 1)
                assert row is not None
                assert "embedding-api-secret" not in row.embedding_api_key_ciphertext
                assert "llm-api-secret" not in row.llm_api_key_ciphertext
                assert "api-secret" not in repr(row.config_json)
        finally:
            async with database.session() as session:
                row = await session.get(ModelProviderSettings, 1)
                if backup is None:
                    if row is not None:
                        await session.delete(row)
                else:
                    if row is None:
                        row = ModelProviderSettings(id=1)
                        session.add(row)
                    for name, value in backup.items():
                        setattr(row, name, value)
            await database.dispose()

    asyncio.run(scenario())
