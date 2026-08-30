from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field

from app.modules.admin.auth import (
    ADMIN_SESSION_COOKIE,
    AdminSession,
    authenticate_admin,
    create_session_token,
    require_admin,
)


router = APIRouter(prefix="/auth")


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=500)


class AdminSessionData(BaseModel):
    username: str
    csrf_token: str
    expires_at: int


class AdminSessionResponse(BaseModel):
    data: AdminSessionData
    request_id: str


def _response_data(session: AdminSession) -> AdminSessionData:
    return AdminSessionData(
        username=session.username,
        csrf_token=session.csrf_token,
        expires_at=session.expires_at,
    )


@router.post("/login", response_model=AdminSessionResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
) -> AdminSessionResponse:
    settings = request.app.state.settings
    authenticate_admin(settings, payload.username, payload.password)
    token, session = create_session_token(settings, payload.username)
    response.set_cookie(
        key=ADMIN_SESSION_COOKIE,
        value=token,
        max_age=settings.admin_session_ttl_seconds,
        httponly=True,
        secure=settings.app_env == "production",
        samesite="strict",
        path="/",
    )
    return AdminSessionResponse(
        data=_response_data(session),
        request_id=request.state.request_id,
    )


@router.get("/session", response_model=AdminSessionResponse)
async def session_info(
    request: Request,
    session: AdminSession = Depends(require_admin),
) -> AdminSessionResponse:
    return AdminSessionResponse(
        data=_response_data(session),
        request_id=request.state.request_id,
    )


@router.post("/logout", status_code=204)
async def logout(response: Response) -> None:
    response.delete_cookie(ADMIN_SESSION_COOKIE, path="/")
