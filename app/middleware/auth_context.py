from uuid import UUID

from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.errors import error_response
from app.repositories.accounts import WorkspaceRepository
from app.services.exceptions import NotFound

PUBLIC_API_PATHS = frozenset(
    {
        "/api/v1/info",
        "/api/v1/auth/csrf",
        "/api/v1/auth/register",
        "/api/v1/auth/login",
        "/api/v1/auth/password-reset",
        "/api/v1/auth/password-reset/confirm",
    }
)


class AuthContextMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if (
            scope["type"] != "http"
            or not scope["path"].startswith("/api/v1/")
            or scope["path"] in PUBLIC_API_PATHS
        ):
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        request.state.principal = await request.app.state.auth.resolve(
            request.cookies.get("ocr_session")
        )
        request.state.workspace = None
        raw_workspace = request.headers.get("x-workspace-id")
        if raw_workspace and request.state.principal:
            try:
                workspace_id = UUID(raw_workspace)
                async with request.app.state.session_factory() as session:
                    request.state.workspace = await WorkspaceRepository(session).require_access(
                        request.state.principal.user.id, workspace_id
                    )
            except (ValueError, NotFound):
                response = error_response(
                    request.state.request_id, 403, "forbidden", "Workspace access denied."
                )
                await response(scope, receive, send)
                return

        async def private_response(message):
            if message["type"] == "http.response.start":
                from starlette.datastructures import MutableHeaders

                MutableHeaders(scope=message)["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, private_response)
