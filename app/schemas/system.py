from typing import Literal

from pydantic import BaseModel


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"


class ReadinessChecks(BaseModel):
    database: Literal["available", "unavailable"]
    storage: Literal["available", "unavailable"]


class ReadinessResponse(BaseModel):
    status: Literal["ready", "not_ready"]
    checks: ReadinessChecks


class UploadOptions(BaseModel):
    max_upload_bytes: int
    max_document_pages: int
    supported_ocr_languages: list[str]


class DemoLimits(BaseModel):
    """Present only on a public demo: accounts are limited in number and in lifetime."""

    max_accounts: int
    account_lifetime_seconds: int


class ServiceInfo(BaseModel):
    name: str
    version: str
    uploads: UploadOptions
    demo: DemoLimits | None = None
