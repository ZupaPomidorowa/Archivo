import secrets
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Header, HTTPException, Request, Security
from fastapi.security import APIKeyCookie
from itsdangerous import BadData, URLSafeTimedSerializer

from app.core.context import WorkspaceContext
from app.services.auth import Principal, hash_token

session_cookie = APIKeyCookie(
    name="ocr_session",
    scheme_name="SessionCookie",
    auto_error=False,
    description="HTTP-only session cookie issued by POST /api/v1/auth/login.",
)


def require_user(
    request: Request, token: Annotated[str | None, Security(session_cookie)]
) -> Principal:
    principal = getattr(request.state, "principal", None)
    if principal is None:
        raise HTTPException(401)
    return principal


def require_workspace(
    request: Request,
    user: Annotated[Principal, Depends(require_user)],
    workspace_id: Annotated[UUID, Header(alias="X-Workspace-ID")],
) -> WorkspaceContext:
    context = getattr(request.state, "workspace", None)
    if context is None or context.workspace_id != workspace_id:
        raise HTTPException(403)
    return context


def csrf_serializer(request):
    return URLSafeTimedSerializer(
        request.app.state.settings.session_secret.get_secret_value(), salt="ocr-csrf-v1"
    )


def csrf_binding(request):
    return hash_token(request.cookies.get("ocr_session", "anonymous"))


def require_csrf(
    request: Request,
    token: Annotated[str, Header(alias="X-CSRF-Token", min_length=1, max_length=512)],
):
    settings = request.app.state.settings
    origin = request.headers.get("origin")
    if origin and origin not in {settings.public_base_url, *settings.cors_origins}:
        raise HTTPException(403)
    cookie = request.cookies.get("ocr_csrf", "")
    if not cookie or not secrets.compare_digest(token.encode(), cookie.encode()):
        raise HTTPException(403)
    try:
        payload = csrf_serializer(request).loads(token, max_age=3600)
        valid = secrets.compare_digest(payload["binding"], csrf_binding(request))
    except (BadData, KeyError, TypeError):
        valid = False
    if not valid:
        raise HTTPException(403)


def get_storage(request: Request):
    return request.app.state.storage


def get_queue(request: Request):
    return request.app.state.queue


def get_ai(request: Request):
    return request.app.state.ai
