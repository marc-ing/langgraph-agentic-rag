from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from app.modules.agent.routing import ScopeDescriptor
from app.modules.agent.service import AgentAnswer, AgentToolTrace
from app.modules.demo.service import (
    CitationContent,
    CitationView,
    DemoAnswerResult,
    DemoSessionView,
)


KB_ID = "00000000-0000-0000-0000-000000000001"
USER_ID = "00000000-0000-0000-0000-000000000002"
FOLDER_ID = "00000000-0000-0000-0000-000000000003"


class FakeDatabase:
    async def dispose(self):
        return None


class FakeStorage:
    bucket = "test"
    content = b"# Plan\n<script>alert('unsafe')</script>\npermission checked content\n"

    async def initialize(self):
        return None

    async def download_object(self, *, object_key, destination):
        from app.modules.document.storage import DownloadedObject

        destination.write(self.content)
        destination.seek(0)
        return DownloadedObject("test", object_key, len(self.content))


class FakeDemoService:
    def __init__(self):
        self.permission_checks = 0

    async def list_users(self):
        return [{"id": USER_ID, "display_name": "研发用户"}]

    async def list_knowledge_bases(self):
        return [{"id": KB_ID, "name": "企业知识库"}]

    async def create_session(self, **kwargs):
        return DemoSessionView(
            "session-1",
            kwargs["knowledge_base_id"],
            "企业知识库",
            kwargs["user_id"],
            "研发用户",
            9,
            datetime.now() + timedelta(hours=1),
        )

    async def close_session(self, **kwargs):
        return True

    async def visible_folders(self, **kwargs):
        return {"permission_version": 9, "items": [{"id": FOLDER_ID, "name": "研发"}]}

    async def answer(self, **kwargs):
        answer = AgentAnswer(
            knowledge_base_id=KB_ID,
            user_id=USER_ID,
            question=kwargs["question"],
            answer="十月交付。[1]",
            refused=False,
            permission_version=9,
            routed_scopes=(ScopeDescriptor(FOLDER_ID, "研发"),),
            evidence=(),
            tool_trace=(AgentToolTrace("hybrid_search", "ok", 1),),
            llm_model="test-llm",
            retrieval_mode="hybrid_rrf_rerank",
        )
        citation = CitationView(
            "citation-1",
            "计划.md · v1 · 第 2-2 行",
            "document-1",
            "计划.md",
            1,
            {
                "page_number": None,
                "line_start": 2,
                "line_end": 2,
                "heading_path": ["交付计划"],
            },
        )
        return DemoAnswerResult("message-1", answer, (citation,), 123)

    async def assert_permission_version(self, **kwargs):
        self.permission_checks += 1

    async def citation(self, **kwargs):
        return CitationView(
            kwargs["citation_id"],
            "计划.md · v1 · 第 2-2 行",
            "document-1",
            "计划.md",
            1,
            {
                "page_number": None,
                "line_start": 2,
                "line_end": 2,
                "heading_path": ["交付计划"],
            },
        )

    async def citation_content(self, **kwargs):
        citation = await self.citation(**kwargs)
        return CitationContent(
            citation,
            "text/markdown",
            "计划.md",
            "raw/plan.md",
            len(FakeStorage.content),
        )


class FakePdfDemoService(FakeDemoService):
    async def citation(self, **kwargs):
        return CitationView(
            kwargs["citation_id"],
            "计划.pdf · v1 · 第 3 页",
            "document-2",
            "计划.pdf",
            1,
            {"page_number": 3, "line_start": None, "line_end": None},
        )

    async def citation_content(self, **kwargs):
        citation = await self.citation(**kwargs)
        return CitationContent(
            citation,
            "application/pdf",
            "计划.pdf",
            "raw/plan.pdf",
            100,
        )


def client():
    settings = Settings(_env_file=None, app_env="test")
    app = create_app(
        settings,
        database=FakeDatabase(),
        object_storage=FakeStorage(),
    )
    demo = FakeDemoService()
    app.state.demo_service = demo
    return TestClient(app), demo


def test_demo_api_supports_no_login_session_sse_and_permission_checked_citation():
    browser, demo = client()
    with browser:
        users = browser.get("/api/v1/demo/users")
        knowledge_bases = browser.get("/api/v1/demo/knowledge-bases")
        session = browser.post(
            "/api/v1/demo/sessions",
            json={"user_id": USER_ID, "knowledge_base_id": KB_ID},
        )
        folders = browser.get("/api/v1/demo/sessions/session-1/folders")
        answer = browser.post(
            "/api/v1/demo/sessions/session-1/messages",
            headers={"Accept": "text/event-stream"},
            json={"question": "什么时候交付？"},
        )
        citation = browser.get(
            "/api/v1/demo/sessions/session-1/citations/citation-1"
        )
        content = browser.get(
            "/api/v1/demo/sessions/session-1/citations/citation-1/content"
        )
        view = browser.get(
            "/api/v1/demo/sessions/session-1/citations/citation-1/view#L2"
        )

    assert users.status_code == 200
    assert users.json()["data"]["items"][0] == {
        "id": USER_ID,
        "display_name": "研发用户",
    }
    assert knowledge_bases.status_code == 200
    assert session.status_code == 201
    assert folders.json()["data"]["items"] == [{"id": FOLDER_ID, "name": "研发"}]
    assert answer.status_code == 200
    assert answer.headers["content-type"].startswith("text/event-stream")
    assert "event: meta" in answer.text
    assert "event: route" in answer.text
    assert "event: token" in answer.text
    assert "event: citation" in answer.text
    assert "event: done" in answer.text
    assert "秘密" not in answer.text
    assert demo.permission_checks >= 2
    assert citation.json()["data"]["document_name"] == "计划.md"
    assert content.content == FakeStorage.content
    assert content.headers["cache-control"] == "private, no-store"
    assert view.status_code == 200
    assert view.headers["content-type"].startswith("text/html")
    assert 'class="source-line cited-line" id="L2"' in view.text
    assert "第 2-2 行 · 交付计划" in view.text
    assert "&lt;script&gt;alert(&#x27;unsafe&#x27;)&lt;/script&gt;" in view.text
    assert "<script>alert" not in view.text
    assert "/citations/citation-1/content" in view.text


def test_demo_page_is_public_and_does_not_redirect_to_admin_login():
    browser, _ = client()
    with browser:
        response = browser.get("/demo")

    assert response.status_code == 200
    assert "选择问答身份" in response.text


def test_pdf_citation_view_redirects_to_authorized_content_page():
    browser, _ = client()
    browser.app.state.demo_service = FakePdfDemoService()
    with browser:
        response = browser.get(
            "/api/v1/demo/sessions/session-1/citations/citation-1/view",
            follow_redirects=False,
        )

    assert response.status_code == 303
    assert response.headers["location"].endswith(
        "/api/v1/demo/sessions/session-1/citations/citation-1/content#page=3"
    )
