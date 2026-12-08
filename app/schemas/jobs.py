from enum import StrEnum
from typing import Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from app.schemas.common import PaginationParams, ResponseModel, Timestamp


class ProcessingStatus(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class ProcessingError(ResponseModel):
    code: Literal["invalid_document", "ocr_failed", "queue_unavailable", "processing_failed"]
    message: str = Field(min_length=1, max_length=300, description="Safe, user-facing explanation.")


class JobRead(ResponseModel):
    id: UUID
    workspace_id: UUID
    document_id: UUID
    status: ProcessingStatus
    progress: int | None = Field(default=None, ge=0, le=100, description="Percent, if known.")
    created_at: Timestamp
    started_at: Timestamp | None = None
    finished_at: Timestamp | None = None
    error: ProcessingError | None = None
    can_resubmit: bool = Field(
        default=False, description="The job is awaiting dispatch or its queue submission failed."
    )
    processing_mode: Literal["external", "development_fake"] = "external"
    ocr_mode: Literal["auto", "printed", "handwritten", "llm", "mix"] = "auto"

    @model_validator(mode="after")
    def validate_state(self) -> Self:
        terminal = self.status in {ProcessingStatus.COMPLETED, ProcessingStatus.FAILED}
        if terminal != (self.finished_at is not None):
            raise ValueError("Only terminal jobs must have a finished_at timestamp.")
        if (self.status == ProcessingStatus.FAILED) != (self.error is not None):
            raise ValueError("Only failed jobs must have an error.")
        if self.status == ProcessingStatus.COMPLETED and self.progress != 100:
            raise ValueError("Completed jobs must report 100 percent progress.")
        if self.started_at is not None and self.started_at < self.created_at:
            raise ValueError("A job cannot start before it is created.")
        if self.finished_at is not None and self.finished_at < (self.started_at or self.created_at):
            raise ValueError("A job cannot finish before it is created or started.")
        return self


class JobListParams(PaginationParams):
    document_id: UUID | None = None
    status: ProcessingStatus | None = None
    sort_order: Literal["asc", "desc"] = "desc"
