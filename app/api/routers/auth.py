import secrets
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response

from app.api.contracts.common import ERRORS
from app.api.dependencies import csrf_binding, csrf_serializer, require_csrf, require_user
from app.repositories.accounts import WorkspaceRepository
from app.schemas.common import PaginatedResponse, PaginationParams
from app.schemas.users import (
    AccountDeletion,
    CsrfTokenRead,
    LoginRequest,
    PasswordChange,
    PasswordResetAccepted,
    PasswordResetConfirm,
    PasswordResetRequest,
    ProfileUpdate,
    RegisterRequest,
    SessionRead,
    UserRead,
)
from app.schemas.workspaces import WorkspaceRead
from app.services.account import AccountService
from app.services.auth import Principal

router = APIRouter(
    tags=["Accounts"],
    responses={code: ERRORS[code] for code in (400, 401, 403, 409, 422, 429, 503)},
)
CSRF = [Depends(require_csrf)]


def set_cookie(request, response, name, value, max_age):
    response.set_cookie(
        name,
        value,
        max_age=max_age,
        secure=request.app.state.settings.environment == "production",
        httponly=True,
        samesite="lax",
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"


async def throttle(request, action, identity):
    await request.app.state.throttle.check(
        action, request.client.host if request.client else "unknown", identity
    )


@router.get("/auth/csrf", response_model=CsrfTokenRead, summary="Obtain a CSRF token")
async def csrf(request: Request, response: Response):
    token = csrf_serializer(request).dumps(
        {"binding": csrf_binding(request), "nonce": secrets.token_urlsafe(32)}
    )
    set_cookie(request, response, "ocr_csrf", token, 3600)
    return CsrfTokenRead(csrf_token=token)


@router.post(
    "/auth/register",
    response_model=UserRead,
    status_code=201,
    dependencies=CSRF,
    summary="Register an account",
)
async def register(request: Request, response: Response, body: RegisterRequest):
    await throttle(request, "register", str(body.email))
    response.headers["Cache-Control"] = "no-store"
    return await request.app.state.auth.register(str(body.email), body.password.get_secret_value())


@router.post(
    "/auth/login", response_model=SessionRead, dependencies=CSRF, summary="Create a session"
)
async def login(request: Request, response: Response, body: LoginRequest):
    await throttle(request, "login", str(body.email))
    user, token, expires = await request.app.state.auth.login(
        str(body.email), body.password.get_secret_value(), request.cookies.get("ocr_session")
    )
    set_cookie(
        request, response, "ocr_session", token, request.app.state.settings.session_lifetime_seconds
    )
    response.delete_cookie("ocr_csrf", path="/")
    return SessionRead(user=user, expires_at=expires)


@router.post(
    "/auth/logout",
    status_code=204,
    response_class=Response,
    dependencies=CSRF,
    summary="End the current session",
)
async def logout(
    request: Request, response: Response, principal: Annotated[Principal, Depends(require_user)]
):
    await request.app.state.auth.logout(principal)
    response.delete_cookie("ocr_session", path="/")
    response.delete_cookie("ocr_csrf", path="/")


@router.get("/auth/me", response_model=UserRead, summary="Read the signed-in user")
async def current_user(principal: Annotated[Principal, Depends(require_user)]):
    return principal.user


@router.patch(
    "/auth/me",
    response_model=UserRead,
    dependencies=CSRF,
    summary="Update the signed-in user's profile",
)
async def update_profile(
    request: Request,
    response: Response,
    body: ProfileUpdate,
    principal: Annotated[Principal, Depends(require_user)],
):
    """Set or clear (null) the display name shown in the account menu."""
    response.headers["Cache-Control"] = "no-store"
    service = AccountService(request.app.state.session_factory, request.app.state.storage)
    return await service.update_profile(principal, body)


@router.post(
    "/auth/password",
    status_code=204,
    response_class=Response,
    dependencies=CSRF,
    summary="Change the password",
)
async def change_password(
    request: Request, body: PasswordChange, principal: Annotated[Principal, Depends(require_user)]
):
    """Requires the current password (400 incorrect_password otherwise; throttled).

    This session stays signed in; all other sessions and pending reset links stop working.
    """
    await throttle(request, "account", str(principal.user.id))
    service = AccountService(request.app.state.session_factory, request.app.state.storage)
    await service.change_password(
        principal, body.current_password.get_secret_value(), body.new_password.get_secret_value()
    )


@router.delete(
    "/auth/me",
    status_code=204,
    response_class=Response,
    dependencies=CSRF,
    summary="Delete the account and all its documents",
)
async def delete_account(
    request: Request,
    response: Response,
    body: AccountDeletion,
    principal: Annotated[Principal, Depends(require_user)],
):
    """Permanently delete the account, its personal workspace, every document and file, and
    all chats. Requires the password (400 incorrect_password otherwise; throttled). Cannot be
    undone; backups are the only copy afterwards.
    """
    await throttle(request, "account", str(principal.user.id))
    service = AccountService(request.app.state.session_factory, request.app.state.storage)
    await service.delete_account(principal, body.password.get_secret_value())
    response.delete_cookie("ocr_session", path="/")
    response.delete_cookie("ocr_csrf", path="/")


@router.post(
    "/auth/password-reset",
    response_model=PasswordResetAccepted,
    status_code=202,
    dependencies=CSRF,
    summary="Request password reset instructions",
)
async def request_password_reset(
    request: Request, response: Response, background: BackgroundTasks, body: PasswordResetRequest
):
    await throttle(request, "reset", str(body.email))
    if not request.app.state.mailer.available:
        raise HTTPException(503)
    response.headers["Cache-Control"] = "no-store"
    background.add_task(request.app.state.auth.request_reset, str(body.email))
    return PasswordResetAccepted()


@router.post(
    "/auth/password-reset/confirm",
    status_code=204,
    response_class=Response,
    dependencies=CSRF,
    summary="Reset a password",
)
async def confirm_password_reset(request: Request, response: Response, body: PasswordResetConfirm):
    await throttle(request, "confirm", body.token.get_secret_value())
    await request.app.state.auth.confirm_reset(
        body.token.get_secret_value(), body.password.get_secret_value()
    )
    response.delete_cookie("ocr_session", path="/")
    response.delete_cookie("ocr_csrf", path="/")
    response.headers["Cache-Control"] = "no-store"


@router.get(
    "/workspaces",
    response_model=PaginatedResponse[WorkspaceRead],
    tags=["Workspaces"],
    summary="List the user's workspaces",
)
async def list_workspaces(
    request: Request,
    principal: Annotated[Principal, Depends(require_user)],
    params: Annotated[PaginationParams, Query()],
):
    async with request.app.state.session_factory() as session:
        return await WorkspaceRepository(session).list_for_user(
            principal.user.id, limit=params.limit, offset=params.offset
        )
