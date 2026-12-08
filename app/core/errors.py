from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

from app.schemas.errors import (
    DuplicateDocumentError,
    DuplicateDocumentResponse,
    ErrorBody,
    ErrorResponse,
    QueueSubmissionError,
    QueueSubmissionResponse,
    ValidationIssue,
)
from app.services.exceptions import (
    ArtifactUnavailable,
    Conflict,
    DuplicateDocument,
    IncorrectPassword,
    IntegrationUnavailable,
    InvalidCredentials,
    InvalidFolderMove,
    InvalidReference,
    InvalidResetToken,
    InvalidUploadOptions,
    NotFound,
    NotInTrash,
    QueueSubmissionFailed,
    RegistrationClosed,
    RestoreConflict,
    RestoreWindowExpired,
    UnsupportedMediaType,
)
from app.services.storage import FileTooLarge, InvalidFile
from app.services.throttling import Throttled


def error_response(
    request_id: str,
    status_code: int,
    code: str,
    message: str,
    *,
    details: list[ValidationIssue] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    body = ErrorResponse(
        error=ErrorBody(code=code, message=message, request_id=request_id, details=details or [])
    )
    return JSONResponse(body.model_dump(), status_code=status_code, headers=headers)


async def handle_http_error(request: Request, exc: HTTPException) -> JSONResponse:
    try:
        message = HTTPStatus(exc.status_code).phrase
    except ValueError:
        message = "Request failed"
    # Exception details may contain internal data. Only return the public status phrase.
    return error_response(
        request.state.request_id,
        exc.status_code,
        message.lower().replace(" ", "_"),
        message,
        headers=exc.headers,
    )


async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    # Pydantic's raw errors include input values and sometimes exception messages.
    # Return locations/types without reflecting passwords, tokens, or document text.
    details = [
        ValidationIssue(location=list(error["loc"]), type=error["type"]) for error in exc.errors()
    ]
    return error_response(
        request.state.request_id,
        422,
        "validation_error",
        "Request validation failed.",
        details=details,
    )


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(HTTPException, handle_http_error)
    app.add_exception_handler(RequestValidationError, handle_validation_error)
    for exception in (
        InvalidFolderMove,
        IncorrectPassword,
        ArtifactUnavailable,
        RestoreWindowExpired,
        RestoreConflict,
        NotInTrash,
        IntegrationUnavailable,
        RegistrationClosed,
        InvalidReference,
        Conflict,
        InvalidCredentials,
        InvalidResetToken,
        NotFound,
        Throttled,
        InvalidFile,
        FileTooLarge,
        UnsupportedMediaType,
        InvalidUploadOptions,
    ):
        app.add_exception_handler(exception, handle_service_error)
    app.add_exception_handler(DuplicateDocument, handle_upload_error)
    app.add_exception_handler(QueueSubmissionFailed, handle_upload_error)


async def handle_upload_error(request: Request, exc: Exception) -> JSONResponse:
    headers = {"Cache-Control": "no-store"}
    if isinstance(exc, DuplicateDocument):
        body = DuplicateDocumentResponse(
            error=DuplicateDocumentError(
                message="This document already exists.",
                request_id=request.state.request_id,
                existing_document_id=exc.document_id,
                in_trash=exc.in_trash,
            )
        )
        status = 409
    else:
        body = QueueSubmissionResponse(
            error=QueueSubmissionError(
                message="Document saved. Processing could not be queued; retry submission.",
                request_id=request.state.request_id,
                document_id=exc.document_id,
                job_id=exc.job_id,
                retry_url=f"/api/v1/jobs/{exc.job_id}/resubmit",
            )
        )
        status = 503
        headers["Location"] = f"/api/v1/jobs/{exc.job_id}"
    return JSONResponse(body.model_dump(mode="json"), status_code=status, headers=headers)


async def handle_service_error(request: Request, exc: Exception) -> JSONResponse:
    if isinstance(exc, InvalidReference):
        # Same envelope as request validation, pointing at the offending field.
        return error_response(
            request.state.request_id,
            422,
            "validation_error",
            "The selected folder or tag does not exist in this workspace.",
            details=[ValidationIssue(location=["body", exc.field], type="invalid_reference")],
            headers={"Cache-Control": "no-store"},
        )
    errors = {
        IncorrectPassword: (400, "incorrect_password", "The current password is incorrect."),
        InvalidFolderMove: (
            409,
            "invalid_move",
            "A folder can't be moved into itself or one of its subfolders.",
        ),
        ArtifactUnavailable: (
            409,
            "artifact_unavailable",
            "The searchable PDF is not available for this document yet.",
        ),
        RestoreWindowExpired: (
            409,
            "restore_window_expired",
            "The 30-day restore window has ended for this document.",
        ),
        RestoreConflict: (
            409,
            "restore_conflict",
            "The same document is already in your archive. Delete one of the copies first.",
        ),
        NotInTrash: (409, "not_in_trash", "Move the document to trash before deleting it."),
        IntegrationUnavailable: (
            503,
            "service_unavailable",
            "The AI service is not configured or is unavailable. Try again later.",
        ),
        RegistrationClosed: (
            503,
            "registration_closed",
            "No new accounts can be created right now. Try again later.",
        ),
        FileTooLarge: (413, "content_too_large", "The file exceeds the upload size limit."),
        InvalidFile: (
            400,
            "invalid_document",
            "The file is empty, damaged, encrypted, or exceeds document limits.",
        ),
        UnsupportedMediaType: (
            415,
            "unsupported_media_type",
            "Upload a PDF, JPEG, PNG, TIFF, or WebP file.",
        ),
        InvalidUploadOptions: (
            422,
            "validation_error",
            "Use a valid filename and configured OCR languages.",
        ),
        Conflict: (409, "conflict", "The request conflicts with an existing resource."),
        InvalidCredentials: (401, "unauthorized", "Invalid email or password."),
        InvalidResetToken: (400, "invalid_reset_token", "The reset token is invalid or expired."),
        NotFound: (404, "not_found", "Resource not found."),
        Throttled: (429, "too_many_requests", "Too many attempts. Try again later."),
    }
    status, code, message = next(value for kind, value in errors.items() if isinstance(exc, kind))
    headers = {"Cache-Control": "no-store"}
    if isinstance(exc, Throttled):
        headers["Retry-After"] = str(exc.retry_after)
    return error_response(request.state.request_id, status, code, message, headers=headers)
