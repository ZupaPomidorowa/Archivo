import logging
from time import perf_counter
from uuid import uuid4

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import error_response

logger = logging.getLogger("ocr.requests")


class RequestContextMiddleware:
    """Attach server-generated request IDs and log metadata without request content."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id
        started_at = perf_counter()
        response_started = False
        status_code = 500

        async def send_with_request_id(message: Message) -> None:
            nonlocal response_started, status_code
            if message["type"] == "http.response.start":
                response_started = True
                status_code = message["status"]
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception as exc:
            # Do not log exception messages/tracebacks: they can contain secrets or SQL data.
            logger.error(
                "request_failed request_id=%s exception_type=%s", request_id, type(exc).__name__
            )
            if response_started:
                raise
            response = error_response(
                request_id, 500, "internal_server_error", "An unexpected error occurred."
            )
            await response(scope, receive, send_with_request_id)
        finally:
            # A route template avoids logging IDs, raw paths, and query-string tokens.
            route = getattr(scope.get("route"), "path", "unmatched")
            logger.info(
                "request_completed request_id=%s method=%s route=%s status=%s duration_ms=%.2f",
                request_id,
                scope["method"],
                route,
                status_code,
                (perf_counter() - started_at) * 1000,
            )
