from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from app.modules.retrieval.service import RetrievalResult, RetrievedChunk


class FakeDatabase:
    async def dispose(self) -> None:
        return None


class FakeStorage:
    bucket = "test"

    async def initialize(self) -> None:
        return None


class FakeRetrievalService:
    def __init__(self) -> None:
        self.calls = []

    async def search(self, **kwargs):
        self.calls.append(kwargs)
        return RetrievalResult(
            knowledge_base_id=kwargs["knowledge_base_id"],
            user_id=kwargs["user_id"],
            query=kwargs["query"],
            permission_version=9,
            allowed_folder_ids=("folder-1",),
            chunks=(
                RetrievedChunk(
                    chunk_id="chunk-1",
                    score=0.91,
                    text="项目 A 十月交付。",
                    text_sha256="a" * 64,
                    ordinal=0,
                    heading_path=("项目 A",),
                    source_refs=(),
                    knowledge_base_id=kwargs["knowledge_base_id"],
                    folder_scope_id="folder-1",
                    document_id="document-1",
                    document_version_id="version-1",
                    document_name="交付计划.md",
                    version_number=1,
                ),
            ),
            vector_candidate_count=2,
            rejected_candidate_count=1,
            permission_changed_during_query=False,
        )


def client() -> tuple[TestClient, FakeRetrievalService]:
    settings = Settings(
        _env_file=None,
        app_env="test",
        admin_username="admin",
        admin_password="password",
        admin_session_secret="test-session-secret-at-least-32-characters",
    )
    app = create_app(
        settings,
        database=FakeDatabase(),
        object_storage=FakeStorage(),
    )
    retrieval = FakeRetrievalService()
    app.state.retrieval_service = retrieval
    return TestClient(app), retrieval


def test_admin_retrieval_endpoint_requires_csrf_and_serializes_citations():
    test_client, retrieval = client()
    with test_client as browser:
        login = browser.post(
            "/api/v1/auth/login",
            json={"username": "admin", "password": "password"},
        )
        without_csrf = browser.post(
            "/api/v1/admin/knowledge-bases/kb-1/retrieval/user-1",
            json={"query": "什么时候交付？", "limit": 8},
        )
        response = browser.post(
            "/api/v1/admin/knowledge-bases/kb-1/retrieval/user-1",
            headers={"X-CSRF-Token": login.json()["data"]["csrf_token"]},
            json={"query": "什么时候交付？", "limit": 8},
        )

    assert without_csrf.status_code == 403
    assert response.status_code == 200
    assert response.json()["data"]["result_count"] == 1
    assert response.json()["data"]["rejected_candidate_count"] == 1
    assert response.json()["data"]["chunks"][0]["document_name"] == "交付计划.md"
    assert retrieval.calls == [
        {
            "knowledge_base_id": "kb-1",
            "user_id": "user-1",
            "query": "什么时候交付？",
            "limit": 8,
        }
    ]
