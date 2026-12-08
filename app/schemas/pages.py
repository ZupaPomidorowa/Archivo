from typing import Annotated
from uuid import UUID

from pydantic import Field, computed_field

from app.schemas.common import LanguageCode, PageNumber, RequestModel, ResponseModel, Timestamp

PageText = Annotated[str, Field(max_length=1_000_000)]


class PageRead(ResponseModel):
    document_id: UUID
    page_number: PageNumber
    ocr_text: PageText
    corrected_text: PageText | None = None
    language: LanguageCode | None = None
    confidence: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    ocr_model: str | None = Field(default=None, max_length=100)
    revision: int = Field(ge=1)
    updated_at: Timestamp

    @computed_field(description="Corrected text if present, otherwise OCR text; plain text only.")
    @property
    def effective_text(self) -> str:
        return self.corrected_text if self.corrected_text is not None else self.ocr_text


class PageCorrection(RequestModel):
    corrected_text: PageText | None = Field(
        description="Required field: null restores OCR text; an empty string is a deliberate edit."
    )
    expected_revision: int = Field(ge=1, description="Reject stale edits with HTTP 409.")
