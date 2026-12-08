from datetime import date
from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from app.schemas.common import (
    LanguageCode,
    Name,
    PaginationParams,
    PatchRequest,
    RequestModel,
    ResponseModel,
    Timestamp,
    Title,
)
from app.schemas.jobs import ProcessingStatus
from app.schemas.ocr import ModelId

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
DocumentMediaType = Literal[
    "application/pdf", "image/jpeg", "image/png", "image/tiff", "image/webp"
]
TagIDs = Annotated[list[UUID], Field(max_length=50)]


class ExtractedAmount(RequestModel):
    value: Decimal = Field(max_digits=18, decimal_places=4, allow_inf_nan=False)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")


class DocumentMetadata(RequestModel):
    """Structured values only; raw provider responses are never part of the public schema."""

    dates: list[date] = Field(default_factory=list, max_length=100)
    amounts: list[ExtractedAmount] = Field(default_factory=list, max_length=100)
    senders: list[Name] = Field(default_factory=list, max_length=100)


class DocumentSuggestions(ResponseModel):
    title: Title | None = None
    summary: str | None = Field(default=None, max_length=10000)
    document_type: Name | None = None
    tags: list[Name] = Field(default_factory=list, max_length=50)
    metadata: DocumentMetadata | None = None


class DocumentRead(ResponseModel):
    id: UUID
    workspace_id: UUID
    original_filename: Title
    media_type: DocumentMediaType
    size_bytes: int = Field(gt=0)
    status: ProcessingStatus
    page_count: int | None = Field(default=None, ge=0)
    title: Title | None = None
    document_date: date | None = None
    document_type: Name | None = None
    folder_id: UUID | None = None
    tag_ids: TagIDs = Field(default_factory=list)
    metadata: DocumentMetadata | None = None
    ai_suggestions: DocumentSuggestions | None = None
    searchable_pdf_available: bool = False
    searchable_pdf_outdated: bool = Field(
        default=False,
        description="True when pages were corrected: the PDF's text layer still holds OCR text.",
    )
    created_at: Timestamp
    updated_at: Timestamp
    deleted_at: Timestamp | None = None
    restore_until: Timestamp | None = None


class DocumentUpdate(PatchRequest):
    """Omitted fields stay unchanged; null clears nullable fields; [] clears tags."""

    title: Title | None = None
    document_date: date | None = None
    document_type: Name | None = None
    folder_id: UUID | None = None
    tag_ids: TagIDs = Field(default_factory=list)
    metadata: DocumentMetadata | None = None


class UploadAccepted(ResponseModel):
    document_id: UUID
    job_id: UUID
    status: Literal["queued"] = "queued"


class DocumentFilters(PaginationParams):
    folder_id: UUID | None = None
    tag_ids: Annotated[list[UUID], Field(max_length=50)] = Field(
        default_factory=list, description="Repeated tag_ids parameters; match all selected tags."
    )
    document_type: Name | None = None
    uploaded_from: Timestamp | None = None
    uploaded_to: Timestamp | None = None
    document_date_from: date | None = None
    document_date_to: date | None = None

    @model_validator(mode="after")
    def validate_ranges(self) -> Self:
        if (
            self.uploaded_from is not None
            and self.uploaded_to is not None
            and self.uploaded_from > self.uploaded_to
        ):
            raise ValueError("uploaded_from must not be later than uploaded_to.")
        if (
            self.document_date_from is not None
            and self.document_date_to is not None
            and self.document_date_from > self.document_date_to
        ):
            raise ValueError("document_date_from must not be later than document_date_to.")
        return self


class DocumentListParams(DocumentFilters):
    status: ProcessingStatus | None = None
    in_trash: bool = Field(
        default=False, description="False lists active documents; true lists trash."
    )
    without_folder: bool = Field(
        default=False, description="Only documents that are in no folder (top level)."
    )
    sort_by: Literal["created_at", "title", "name", "document_date", "page_count"] = Field(
        default="created_at",
        description="`name` sorts by title, or file name when untitled, ignoring case.",
    )
    sort_order: Literal["asc", "desc"] = "desc"

    @model_validator(mode="after")
    def validate_folder_choice(self) -> Self:
        if self.without_folder and self.folder_id is not None:
            raise ValueError("Use either folder_id or without_folder, not both.")
        return self


class ReprocessRequest(RequestModel):
    """Settings for reading a stored document again; omitted fields use the account's saved ones."""

    ocr_mode: Literal["auto", "printed", "handwritten", "llm", "mix"] = "auto"
    ocr_models: list[ModelId] = Field(default_factory=list, max_length=16)
    ocr_languages: list[LanguageCode] = Field(default_factory=list, max_length=8)
    ocr_preprocess: bool | None = None
