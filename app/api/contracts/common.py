from typing import Annotated, NoReturn
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Security
from fastapi.security import APIKeyCookie

from app.schemas.errors import ErrorResponse

session_cookie = APIKeyCookie(
    name="ocr_session",
    scheme_name="SessionCookie",
    description="HTTP-only session cookie issued by POST /api/v1/auth/login.",
)


def workspace_header(
    workspace_id: Annotated[
        UUID, Header(alias="X-Workspace-ID", description="Workspace in which the user is a member.")
    ],
) -> UUID:
    """Describe the header only; real membership checks belong to the context implementation."""
    return workspace_id


def csrf_header(
    token: Annotated[
        str,
        Header(
            alias="X-CSRF-Token",
            min_length=1,
            max_length=512,
            description="Token from GET /api/v1/auth/csrf, sent with the same browser cookies.",
        ),
    ],
) -> str:
    return token


CSRF = [Depends(csrf_header)]
SESSION = [Security(session_cookie)]


def error_docs(code: str, description: str) -> dict:
    return {
        "model": ErrorResponse,
        "description": description,
        "content": {
            "application/json": {
                "example": {
                    "error": {
                        "code": code,
                        "message": description,
                        "request_id": "a60614ef613f49a58ba68c2d1dd4ca04",
                        "details": [],
                    }
                }
            }
        },
    }


ERRORS = {
    400: error_docs("bad_request", "The request is malformed or cannot be accepted."),
    401: error_docs("unauthorized", "The credentials or session are missing, invalid, or expired."),
    403: error_docs("forbidden", "Workspace access or CSRF validation failed."),
    404: error_docs("not_found", "The resource is missing or belongs to another workspace."),
    409: error_docs("conflict", "The request conflicts with the current resource state."),
    413: error_docs("content_too_large", "The file exceeds the 50 MiB upload limit."),
    415: error_docs("unsupported_media_type", "The file type is not supported."),
    422: error_docs("validation_error", "Request validation failed."),
    429: error_docs("too_many_requests", "The request limit has been exceeded."),
    500: error_docs("internal_server_error", "An unexpected error occurred."),
    503: error_docs("service_unavailable", "The processing or AI service is unavailable."),
}


def planned_router(prefix: str, tag: str, *, workspace: bool = True) -> APIRouter:
    statuses = (401, 403, 404, 422, 500) if workspace else (422, 500)
    return APIRouter(
        prefix=prefix,
        tags=[tag],
        dependencies=[*SESSION, Depends(workspace_header)] if workspace else [],
        responses={status: ERRORS[status] for status in statuses},
    )


def contract_only() -> NoReturn:
    raise NotImplementedError("This declaration is for OpenAPI generation, not live routing.")
