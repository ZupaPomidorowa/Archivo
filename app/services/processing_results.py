"""Values exchanged between the worker and `ProcessingRepository`."""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from uuid import UUID

MAX_PAGE_TEXT = 1_000_000
LANGUAGE_CODE = re.compile(r"[a-z]{3}(?:_[a-z]+)?")

# Fixed, safe messages: no exception text, paths, or document content ever reaches users.
ERROR_MESSAGES = {
    "invalid_document": "The document could not be read. Check the file and upload it again.",
    "ocr_failed": "Text recognition failed for this document.",
    "processing_failed": "Processing failed because of an internal error.",
}
WorkerErrorCode = Literal["invalid_document", "ocr_failed", "processing_failed"]
HeartbeatResult = Literal["ok", "trashed", "lost"]


class PageCountMismatch(Exception):
    """A result has fewer pages than the document already stores; writing it would orphan
    pages (and their user corrections), so nothing is written."""


@dataclass(frozen=True)
class ClaimedJob:
    """What the worker needs to process a job it has just claimed."""

    workspace_id: UUID
    document_id: UUID
    job_id: UUID
    original_storage_key: str
    media_type: str
    page_count: int | None
    ocr_languages: tuple[str, ...]
    ocr_mode: Literal["auto", "printed", "handwritten", "llm", "mix"] = "auto"
    # Models the uploader allowed; empty means no limit.
    ocr_models: tuple[str, ...] = ()
    # Automatic preprocessing (orientation, deskew); False leaves pages as uploaded.
    ocr_preprocess: bool = True
    # LLM models the uploader picked, and their encrypted OpenRouter key (a Fernet token; the
    # worker decrypts it only while processing; never shown in logs or reprs).
    llm_models: tuple[str, ...] = ()
    llm_key: str = field(default="", repr=False)
    # Filled by the processor with the usage of each language model call it makes (a mutable
    # list on a frozen job, so spending is recorded even when the job later fails or retries).
    llm_usage: list = field(default_factory=list, repr=False, compare=False)
    # Who uploaded it; owner of the key and of the recorded spending.
    created_by: UUID | None = None


@dataclass(frozen=True)
class PageResult:
    page_number: int
    text: str
    language: str | None = None
    confidence: float | None = None
    truncated: bool = False
    ocr_model: str | None = None

    def __post_init__(self):
        if self.page_number < 1:
            raise ValueError("Page numbers start at 1.")
        if self.language is not None and not LANGUAGE_CODE.fullmatch(self.language):
            raise ValueError("Use a single Tesseract language code.")
        if self.confidence is not None and not 0 <= self.confidence <= 1:
            raise ValueError("Confidence must be between 0 and 1.")
        if len(self.text) > MAX_PAGE_TEXT:
            object.__setattr__(self, "text", self.text[:MAX_PAGE_TEXT])
            object.__setattr__(self, "truncated", True)


@dataclass(frozen=True)
class DocumentResult:
    pages: tuple[PageResult, ...]
    # A generated searchable PDF in the job's temporary folder, or None if there is none.
    searchable_pdf: Path | None = None

    def __post_init__(self):
        numbers = [page.page_number for page in self.pages]
        if not numbers or numbers != list(range(1, len(numbers) + 1)):
            raise ValueError("A document has pages numbered 1..n without gaps.")
