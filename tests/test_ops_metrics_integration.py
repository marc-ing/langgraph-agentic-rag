import asyncio
import os

import httpx2 as httpx
import pytest

from app.core.config import Settings
from app.core.database import Database
from app.main import create_app


pytestmark = pytest.mark.integration


class FakeStorage:
    bucket = "test"

    async def initialize(self):
        return None

    async def ping(self):
        return None


def test_prometheus_metrics_expose_http_and_business_gauges_without_content():
    if os.getenv("RAG_RUN_DB_TESTS") != "1":
        pytest.skip("set RAG_RUN_DB_TESTS=1 to run MySQL integration tests")

    async def scenario() -> None:
        settings = Settings(_env_file=None, app_env="test")
        database = Database(settings)
        app = create_app(settings, database=database, object_storage=FakeStorage())
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                await client.get("/api/v1/ops/health/live")
                response = await client.get("/api/v1/ops/metrics")
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            body = response.text
            assert "rag_http_requests_total" in body
            assert 'route="/health/live"' in body
            assert "rag_active_documents" in body
            assert "rag_ingestion_jobs" in body
            assert "rag_document_versions" in body
            assert "rag_change_events" in body
            assert "question" not in body
        finally:
            await database.dispose()

    asyncio.run(scenario())
