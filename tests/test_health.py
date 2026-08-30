from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.database import DatabaseUnavailableError
from app.main import create_app
from app.modules.document.storage import ObjectStorageUnavailableError
from app.modules.retrieval.qdrant import VectorStoreUnavailableError


class FakeDatabase:
    def __init__(self, *, available: bool = True) -> None:
        self.available = available
        self.disposed = False

    async def ping(self) -> None:
        if not self.available:
            raise DatabaseUnavailableError("test database unavailable")

    async def dispose(self) -> None:
        self.disposed = True


class FakeObjectStorage:
    bucket = "test-documents"

    def __init__(self, *, available: bool = True) -> None:
        self.available = available
        self.initialized = False

    async def initialize(self) -> None:
        self.initialized = True
        if not self.available:
            raise ObjectStorageUnavailableError("test MinIO unavailable")

    async def ping(self) -> None:
        if not self.available:
            raise ObjectStorageUnavailableError("test MinIO unavailable")


class FakeVectorStore:
    def __init__(self, *, available: bool = True) -> None:
        self.available = available

    async def ping(self) -> None:
        if not self.available:
            raise VectorStoreUnavailableError("test Qdrant unavailable")


def build_client(
    *,
    docs_enabled: bool = True,
    database: FakeDatabase | None = None,
    object_storage: FakeObjectStorage | None = None,
    qdrant_enabled: bool = False,
    vector_store: FakeVectorStore | None = None,
) -> TestClient:
    settings = Settings(
        _env_file=None,
        app_env="test",
        docs_enabled=docs_enabled,
        qdrant_enabled=qdrant_enabled,
    )
    return TestClient(
        create_app(
            settings,
            database=database or FakeDatabase(),
            object_storage=object_storage or FakeObjectStorage(),
            vector_store=vector_store,
        )
    )


def test_liveness_returns_service_metadata_and_request_id():
    with build_client() as client:
        response = client.get("/api/v1/ops/health/live")

    assert response.status_code == 200
    body = response.json()
    assert body["data"] == {
        "status": "ok",
        "service": "permission-aware-agentic-rag",
        "version": "0.1.0",
    }
    assert body["request_id"] == response.headers["X-Request-ID"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]


def test_request_id_is_propagated_when_valid():
    with build_client() as client:
        response = client.get(
            "/api/v1/ops/health/live",
            headers={"X-Request-ID": "manual-test-001"},
        )

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "manual-test-001"
    assert response.json()["request_id"] == "manual-test-001"


def test_invalid_request_id_is_replaced():
    with build_client() as client:
        response = client.get(
            "/api/v1/ops/health/live",
            headers={"X-Request-ID": "contains spaces"},
        )

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] != "contains spaces"


def test_readiness_reports_mysql_ok():
    with build_client() as client:
        response = client.get("/api/v1/ops/health/ready")

    assert response.status_code == 200
    assert response.json()["data"] == {
        "status": "ready",
        "checks": {"mysql": "ok", "minio": "ok"},
    }


def test_readiness_fails_closed_when_mysql_is_unavailable():
    with build_client(database=FakeDatabase(available=False)) as client:
        response = client.get("/api/v1/ops/health/ready")

    assert response.status_code == 503
    assert response.json()["data"] == {
        "status": "not_ready",
        "checks": {"mysql": "error", "minio": "ok"},
    }


def test_readiness_fails_closed_when_minio_is_unavailable():
    with build_client(object_storage=FakeObjectStorage(available=False)) as client:
        response = client.get("/api/v1/ops/health/ready")

    assert response.status_code == 503
    assert response.json()["data"] == {
        "status": "not_ready",
        "checks": {"mysql": "ok", "minio": "error"},
    }


def test_readiness_includes_qdrant_when_enabled():
    with build_client(
        qdrant_enabled=True,
        vector_store=FakeVectorStore(),
    ) as client:
        response = client.get("/api/v1/ops/health/ready")

    assert response.status_code == 200
    assert response.json()["data"]["checks"] == {
        "mysql": "ok",
        "minio": "ok",
        "qdrant": "ok",
    }


def test_readiness_fails_closed_when_qdrant_is_unavailable():
    with build_client(
        qdrant_enabled=True,
        vector_store=FakeVectorStore(available=False),
    ) as client:
        response = client.get("/api/v1/ops/health/ready")

    assert response.status_code == 503
    assert response.json()["data"]["checks"]["qdrant"] == "error"


def test_database_is_disposed_during_application_shutdown():
    database = FakeDatabase()

    with build_client(database=database):
        assert database.disposed is False

    assert database.disposed is True


def test_docs_can_be_disabled():
    with build_client(docs_enabled=False) as client:
        response = client.get("/docs")

    assert response.status_code == 404
