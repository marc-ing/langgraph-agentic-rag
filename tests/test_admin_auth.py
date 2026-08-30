from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings
from app.core.database import get_database_session
from app.main import create_app
from app.modules.admin import management_router
from app.modules.admin.auth import (
    AdminSessionInvalidError,
    create_session_token,
    parse_session_token,
)
from app.modules.provider_config.service import ProviderConnectionTestResult


class FakeDatabase:
    async def ping(self) -> None:
        return None

    async def dispose(self) -> None:
        return None


def settings() -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        admin_username="test-admin",
        admin_password="correct-password",
        admin_session_secret="a-test-secret-that-is-long-enough",
    )


def build_client() -> TestClient:
    return TestClient(create_app(settings(), database=FakeDatabase()))


def test_admin_console_is_available_without_exposing_credentials():
    with build_client() as client:
        root = client.get("/", follow_redirects=False)
        page = client.get("/admin")
        stylesheet = client.get("/static/admin.css")
        script = client.get("/static/admin.js")

    assert root.status_code == 307
    assert root.headers["location"] == "/admin"
    assert page.status_code == 200
    assert "权限知识库测试台" in page.text
    assert "correct-password" not in page.text
    assert stylesheet.status_code == 200
    assert script.status_code == 200
    assert "initialize();" in script.text


def test_login_handler_keeps_form_reference_across_async_request():
    with build_client() as client:
        script = client.get("/static/admin.js")

    assert "const form = event.currentTarget;" in script.text
    assert 'formJson(form)' in script.text
    assert "form.reset();" in script.text
    assert "event.currentTarget.reset();" not in script.text


def test_wrong_admin_credentials_are_rejected():
    with build_client() as client:
        response = client.post(
            "/api/v1/auth/login",
            json={"username": "test-admin", "password": "wrong"},
        )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "ADMIN_AUTHENTICATION_FAILED"
    assert "rag_admin_session" not in response.cookies


def test_login_session_cookie_and_logout_flow():
    with build_client() as client:
        login = client.post(
            "/api/v1/auth/login",
            json={"username": "test-admin", "password": "correct-password"},
        )
        session = client.get("/api/v1/auth/session")
        logout = client.post("/api/v1/auth/logout")
        after_logout = client.get("/api/v1/auth/session")

    assert login.status_code == 200
    assert login.json()["data"]["username"] == "test-admin"
    assert login.json()["data"]["csrf_token"]
    assert "HttpOnly" in login.headers["set-cookie"]
    assert "SameSite=strict" in login.headers["set-cookie"]
    assert session.status_code == 200
    assert session.json()["data"]["csrf_token"] == login.json()["data"]["csrf_token"]
    assert logout.status_code == 204
    assert after_logout.status_code == 401


def test_session_signature_tampering_is_rejected():
    current_settings = settings()
    token, _ = create_session_token(current_settings, current_settings.admin_username)
    payload, signature = token.split(".")
    tampered = f"{payload[:-1]}A.{signature}"

    try:
        parse_session_token(current_settings, tampered)
    except AdminSessionInvalidError as exc:
        assert exc.code == "ADMIN_SESSION_INVALID"
    else:
        raise AssertionError("tampered session token was accepted")


def test_admin_api_requires_session_and_csrf_before_database_work():
    with build_client() as client:
        anonymous = client.get("/api/v1/admin/knowledge-bases")
        client.post(
            "/api/v1/auth/login",
            json={"username": "test-admin", "password": "correct-password"},
        )
        missing_csrf = client.post(
            "/api/v1/admin/knowledge-bases",
            json={"name": "test-kb", "root_name": "root"},
        )

    assert anonymous.status_code == 401
    assert anonymous.json()["error"]["code"] == "ADMIN_SESSION_INVALID"
    assert missing_csrf.status_code == 403
    assert missing_csrf.json()["error"]["code"] == "CSRF_VALIDATION_FAILED"


def test_provider_connection_api_uses_csrf_and_returns_safe_result(monkeypatch):
    async def fake_session():
        yield object()

    async def fake_probe(_session, *, payload, **_kwargs):
        assert payload.provider_kind == "llm"
        assert payload.api_key is None
        return ProviderConnectionTestResult(
            provider_kind="llm",
            endpoint=payload.endpoint,
            model=payload.model,
            ok=True,
            latency_ms=12,
            message="接口请求与响应格式验证成功",
        )

    monkeypatch.setattr(management_router, "probe_provider_connection", fake_probe)
    app = create_app(settings(), database=FakeDatabase())
    app.dependency_overrides[get_database_session] = fake_session
    with TestClient(app) as client:
        login = client.post(
            "/api/v1/auth/login",
            json={"username": "test-admin", "password": "correct-password"},
        )
        csrf = login.json()["data"]["csrf_token"]
        response = client.post(
            "/api/v1/admin/provider-settings/test",
            headers={"X-CSRF-Token": csrf},
            json={
                "provider_kind": "llm",
                "endpoint": "https://models.example/v1/chat/completions",
                "model": "chat-a",
            },
        )

    assert response.status_code == 200
    assert response.json()["data"] == {
        "provider_kind": "llm",
        "endpoint": "https://models.example/v1/chat/completions",
        "model": "chat-a",
        "ok": True,
        "latency_ms": 12,
        "message": "接口请求与响应格式验证成功",
        "error_type": None,
    }


def test_production_rejects_default_admin_credentials():
    try:
        Settings(_env_file=None, app_env="production")
    except ValidationError as exc:
        assert "RAG_ADMIN_PASSWORD must be changed" in str(exc)
    else:
        raise AssertionError("production accepted the default admin password")
