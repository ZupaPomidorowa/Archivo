from starlette.exceptions import HTTPException
from starlette.requests import Request

from app.api.dependencies import require_csrf
from app.core.errors import error_response

MULTIPART_OVERHEAD_BYTES = 64 * 1024


class UploadLimitMiddleware:
    """Authenticate before spooling multipart data, and cap bodies even without Content-Length."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or scope["path"].rstrip("/") != "/api/v1/documents"
        ):
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        status = None
        if getattr(request.state, "principal", None) is None:
            status = 401
        elif getattr(request.state, "workspace", None) is None:
            status = 422
        else:
            try:
                require_csrf(request, request.headers.get("x-csrf-token", ""))
            except HTTPException:
                status = 403
        if status:
            response = error_response(
                request.state.request_id,
                status,
                "unauthorized" if status == 401 else "invalid_upload_context",
                "Valid session, workspace, and CSRF token are required.",
            )
            await response(scope, receive, send)
            return
        limit = request.app.state.settings.max_upload_bytes + MULTIPART_OVERHEAD_BYTES
        try:
            declared_size = int(request.headers.get("content-length", "0"))
        except ValueError:
            declared_size = -1
        if declared_size < 0 or declared_size > limit:
            response = error_response(
                request.state.request_id,
                413 if declared_size > limit else 400,
                "content_too_large" if declared_size > limit else "bad_request",
                "The upload request cannot be accepted.",
            )
            await response(scope, receive, send)
            return
        consumed = 0

        async def bounded_receive():
            nonlocal consumed
            message = await receive()
            if message["type"] == "http.request":
                consumed += len(message.get("body", b""))
                if consumed > limit:
                    # Starlette closes all partially spooled files on parser exceptions.
                    raise HTTPException(413)
            return message

        await self.app(scope, bounded_receive, send)
