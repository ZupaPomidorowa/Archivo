from decimal import Decimal
from typing import Literal

from pydantic import Field

from app.schemas.common import ResponseModel, Timestamp


class AIUsage(ResponseModel):
    period_start: Timestamp = Field(description="Start of the current calendar month (UTC).")
    answers: int = Field(ge=0, description="Chat answers this month.")
    ocr_requests: int = Field(ge=0, description="Language model calls made to read pages (OCR).")
    input_tokens: int | None = Field(
        default=None, description="Chat and OCR together; null when no provider reported it."
    )
    output_tokens: int | None = None
    cost_usd: Decimal | None = Field(
        default=None, description="Chat and OCR together; null when no cost was recorded."
    )


class ServiceStatus(ResponseModel):
    processing: Literal["unavailable", "development_fake", "external"]
    ai: Literal["unavailable", "development_fake", "configured"]


class WorkspaceUsage(ResponseModel):
    documents: int = Field(ge=0)
    documents_in_trash: int = Field(ge=0)
    pages: int = Field(ge=0)
    storage_bytes: int = Field(ge=0, description="Originals, including trash until it is purged.")
    ai_this_month: AIUsage
    services: ServiceStatus
