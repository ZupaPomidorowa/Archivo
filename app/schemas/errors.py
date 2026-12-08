from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class ValidationIssue(BaseModel):
    location: list[str | int]
    type: str
    message: str = "Invalid value."


class ErrorBody(BaseModel):
    code: str
    message: str
    request_id: str
    details: list[ValidationIssue] = Field(default_factory=list)


class ErrorResponse(BaseModel):
    error: ErrorBody


class DuplicateDocumentError(ErrorBody):
    code: Literal["duplicate_document"] = "duplicate_document"
    existing_document_id: UUID
    in_trash: bool


class DuplicateDocumentResponse(BaseModel):
    error: DuplicateDocumentError


class QueueSubmissionError(ErrorBody):
    code: Literal["queue_unavailable"] = "queue_unavailable"
    document_id: UUID
    job_id: UUID
    retry_url: str


class QueueSubmissionResponse(BaseModel):
    error: QueueSubmissionError
