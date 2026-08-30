import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass

from fastapi import Depends, Header, Request

from app.core.config import Settings
from app.core.errors import DomainError


ADMIN_SESSION_COOKIE = "rag_admin_session"


class AdminAuthenticationError(DomainError):
    code = "ADMIN_AUTHENTICATION_FAILED"


class AdminSessionInvalidError(DomainError):
    code = "ADMIN_SESSION_INVALID"


class CsrfValidationError(DomainError):
    code = "CSRF_VALIDATION_FAILED"


@dataclass(frozen=True)
class AdminSession:
    username: str
    csrf_token: str
    expires_at: int


def authenticate_admin(settings: Settings, username: str, password: str) -> None:
    username_matches = hmac.compare_digest(username, settings.admin_username)
    password_matches = hmac.compare_digest(
        password,
        settings.admin_password.get_secret_value(),
    )
    if not username_matches or not password_matches:
        raise AdminAuthenticationError()


def _base64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _base64url_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def create_session_token(settings: Settings, username: str) -> tuple[str, AdminSession]:
    now = int(time.time())
    session = AdminSession(
        username=username,
        csrf_token=secrets.token_urlsafe(24),
        expires_at=now + settings.admin_session_ttl_seconds,
    )
    payload = json.dumps(
        {
            "sub": session.username,
            "csrf": session.csrf_token,
            "iat": now,
            "exp": session.expires_at,
        },
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    encoded_payload = _base64url_encode(payload)
    signature = hmac.new(
        settings.admin_session_secret.get_secret_value().encode("utf-8"),
        encoded_payload.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{encoded_payload}.{_base64url_encode(signature)}", session


def parse_session_token(settings: Settings, token: str) -> AdminSession:
    try:
        encoded_payload, encoded_signature = token.split(".", maxsplit=1)
        expected_signature = hmac.new(
            settings.admin_session_secret.get_secret_value().encode("utf-8"),
            encoded_payload.encode("ascii"),
            hashlib.sha256,
        ).digest()
        supplied_signature = _base64url_decode(encoded_signature)
        if not hmac.compare_digest(expected_signature, supplied_signature):
            raise AdminSessionInvalidError()
        payload = json.loads(_base64url_decode(encoded_payload))
        username = str(payload["sub"])
        csrf_token = str(payload["csrf"])
        expires_at = int(payload["exp"])
    except AdminSessionInvalidError:
        raise
    except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        raise AdminSessionInvalidError() from exc

    if username != settings.admin_username or expires_at <= int(time.time()):
        raise AdminSessionInvalidError()
    return AdminSession(
        username=username,
        csrf_token=csrf_token,
        expires_at=expires_at,
    )


def require_admin(request: Request) -> AdminSession:
    token = request.cookies.get(ADMIN_SESSION_COOKIE)
    if not token:
        raise AdminSessionInvalidError()
    return parse_session_token(request.app.state.settings, token)


def require_csrf(
    session: AdminSession = Depends(require_admin),
    x_csrf_token: str | None = Header(default=None),
) -> AdminSession:
    if not x_csrf_token or not hmac.compare_digest(x_csrf_token, session.csrf_token):
        raise CsrfValidationError()
    return session
