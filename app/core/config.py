import re
from decimal import Decimal
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEVELOPMENT_SESSION_SECRET = "development-only-change-before-deployment"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="OCR_",
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    app_name: str = "OCR Archive"
    environment: Literal["development", "test", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    database_url: SecretStr = SecretStr("postgresql+psycopg://ocr:ocr@127.0.0.1:5432/ocr_archive")
    storage_path: Path = PROJECT_ROOT / "data" / "documents"
    readiness_timeout_seconds: float = Field(default=3, gt=0, le=60)
    session_secret: SecretStr = SecretStr(DEVELOPMENT_SESSION_SECRET)
    cors_origins: list[str] = Field(default_factory=list)
    public_base_url: str = "http://127.0.0.1:8000"
    session_lifetime_seconds: int = Field(default=86400, ge=60, le=2592000)
    reset_lifetime_seconds: int = Field(default=1800, ge=60, le=86400)
    mail_backend: Literal["development", "smtp"] = "development"
    mail_sink_path: Path = PROJECT_ROOT / "data" / "mail"
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    mail_from: str = "noreply@localhost"
    max_upload_bytes: int = Field(default=50 * 1024 * 1024, ge=1, le=50 * 1024 * 1024)
    max_document_pages: int = Field(default=500, ge=1, le=1000)
    max_image_pixels: int = Field(default=20_000_000, ge=1, le=80_000_000)
    supported_ocr_languages: list[str] = Field(default_factory=lambda: ["eng"])
    processing_backend: Literal["unavailable", "development_fake", "worker"] = "unavailable"
    queue_submission_timeout_seconds: float = Field(default=5, gt=0, le=30)
    fake_processing_delay_seconds: float = Field(default=0.25, ge=0, le=5)
    # Language model for chat and metadata: "unavailable" turns AI off,
    # "development_fake" answers without a model (production rejects it), "anthropic" uses the
    # Claude API, "openai_compatible" any OpenAI-style endpoint such as OpenRouter or Ollama.
    ai_backend: Literal["unavailable", "development_fake", "anthropic", "openai_compatible"] = (
        "unavailable"
    )
    # Seconds between in-process sweeps of expired trash; 0 leaves scheduling to an external job.
    trash_purge_interval_seconds: float = Field(default=0, ge=0, le=86400)

    # Background worker (`python -m app.worker`).
    worker_concurrency: int = Field(default=2, ge=1, le=32)
    worker_poll_seconds: float = Field(default=2, gt=0, le=60)
    worker_lease_seconds: float = Field(default=120, ge=1, le=3600)
    worker_max_claims: int = Field(default=3, ge=1, le=20)
    worker_job_timeout_seconds: float = Field(default=3600, ge=1, le=86400)
    worker_shutdown_grace_seconds: float = Field(default=30, ge=0, le=600)
    # Per-job scratch folders; None uses the system temporary directory.
    worker_temp_path: Path | None = None
    # Trash purge and orphaned-file report run by the worker; 0 turns them off.
    worker_maintenance_interval_seconds: float = Field(default=3600, ge=0, le=86400)

    # Public demo mode; everything is off by default. Accounts whose email is in `permanent_emails`
    # are created with `python -m app.cli create-account`, are never counted and never deleted.
    # All other accounts are temporary: at most `temporary_account_limit` exist at once (0 = no
    # limit), and the worker deletes each one, with its files, `temporary_account_lifetime_seconds`
    # after creation (0 = never), checking every `temporary_account_sweep_seconds`.
    permanent_emails: list[str] = Field(default_factory=list)
    temporary_account_limit: int = Field(default=0, ge=0, le=10_000)
    temporary_account_lifetime_seconds: int = Field(default=0, ge=0, le=30 * 86400)
    temporary_account_sweep_seconds: float = Field(default=60, ge=1, le=3600)
    # OCR pipeline.
    ocr_deskew: bool = True
    ocr_clean: bool = False
    ocr_rotate_threshold: float = Field(default=5, ge=0, le=100)
    text_layer_min_chars: int = Field(default=1, ge=1, le=10_000)
    # Tesseract time limit per page (ocrmypdf --tesseract-timeout and the fallback engine).
    ocr_page_timeout_seconds: float = Field(default=120, ge=1, le=3600)
    # Local neural models installed in the worker: any of "trocr", "doctr",
    # "easyocr". Tesseract is always there. The Docker worker image installs all three. The API
    # reads the same list to show which models users can switch on.
    installed_models: list[Literal["tesseract", "trocr", "doctr", "easyocr"]] = ["tesseract"]
    # OpenRouter: the base URL users' own API keys are used against.
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    trocr_model: str = "microsoft/trocr-large-handwritten"
    # Handwriting beyond the local models: "vision_llm" sends page images to the model configured
    # by OCR_AI_BACKEND (not in the Settings picker; page images leave the server).
    handwriting_backend: Literal["none", "vision_llm"] = "none"
    # Pages are scaled down to this many pixels on the longest side before being read.
    # A local reader (TrOCR, docTR, EasyOCR) that takes longer than this on a job hands it to the
    # next one, an LLM when the job has any. A job without an LLM lets the reader finish.
    handwriting_local_seconds: float = Field(default=60, ge=5, le=3600)
    handwriting_max_side: int = Field(default=2000, ge=500, le=8000)
    # Auto mode reads a page as handwriting when Tesseract's confidence is below this (0-1).
    handwriting_threshold: float = Field(default=0.6, ge=0, le=1)
    # Auto mode sends at most this many pages of one document to the handwriting model.
    handwriting_max_pages: int = Field(default=30, ge=1, le=500)

    # Unused: the queue is PostgreSQL. Reserved for a separate broker.
    queue_broker_url: SecretStr = SecretStr("")
    # LLM provider settings for OCR_AI_BACKEND=anthropic or openai_compatible.
    llm_base_url: str = ""
    llm_api_key: SecretStr = SecretStr("")
    llm_model: str = ""
    llm_timeout_seconds: float = Field(default=120, gt=0, le=600)
    # Document text sent for AI metadata suggestions (about 4 characters per token).
    ai_metadata_max_chars: int = Field(default=24_000, ge=2_000, le=400_000)
    # In-memory answer cache per process; 0 turns it off.
    ai_cache_size: int = Field(default=256, ge=0, le=100_000)
    ai_cache_ttl_seconds: float = Field(default=3600, ge=0, le=86_400)
    # Extra or overriding token prices, USD per million tokens: {"model": [input, output]}.
    llm_prices: dict[str, tuple[Decimal, Decimal]] = Field(default_factory=dict)

    @field_validator("permanent_emails")
    @classmethod
    def normalize_permanent_emails(cls, values: list[str]) -> list[str]:
        return list(dict.fromkeys(value.strip().lower() for value in values if value.strip()))

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: SecretStr) -> SecretStr:
        try:
            url = make_url(value.get_secret_value())
        except ArgumentError:
            raise ValueError("Use a valid PostgreSQL connection URL.") from None
        if url.drivername != "postgresql+psycopg":
            raise ValueError("The database URL must use postgresql+psycopg.")
        return value

    @field_validator("storage_path", "mail_sink_path")
    @classmethod
    def resolve_storage_path(cls, value: Path) -> Path:
        if not value.is_absolute():
            value = PROJECT_ROOT / value
        value = value.resolve()
        public = PROJECT_ROOT / "frontend"
        if value.is_relative_to(public) or public.is_relative_to(value):
            raise ValueError("Private storage must be separate from the frontend directory.")
        return value

    @field_validator("public_base_url")
    @classmethod
    def validate_public_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
        ):
            raise ValueError("Use an HTTP(S) origin without credentials, path, query, or fragment.")
        return value.rstrip("/")

    @field_validator("cors_origins")
    @classmethod
    def reject_wildcard_origins(cls, value: list[str]) -> list[str]:
        if "*" in value:
            raise ValueError("Specify individual CORS origins when using credentials.")
        return value

    @field_validator("supported_ocr_languages")
    @classmethod
    def validate_languages(cls, values: list[str]) -> list[str]:
        if not values or any(not re.fullmatch(r"[a-z]{3}(?:_[a-z]+)?", value) for value in values):
            raise ValueError("Configure supported OCR language codes, such as eng or pol.")
        return list(dict.fromkeys(values))

    @field_validator("llm_prices")
    @classmethod
    def validate_llm_prices(cls, value):
        for model, prices in value.items():
            if not model.strip() or any(not price.is_finite() or price < 0 for price in prices):
                raise ValueError("Prices are non-negative numbers per million tokens.")
        return value

    @field_validator("llm_base_url")
    @classmethod
    def validate_llm_url(cls, value: str) -> str:
        if not value:
            return value
        parsed = urlsplit(value)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Use an HTTP(S) URL without credentials, query, or fragment.")
        return value.rstrip("/")

    @model_validator(mode="after")
    def validate_llm_backend(self) -> Self:
        if self.ai_backend == "openai_compatible" and not (self.llm_base_url and self.llm_model):
            raise ValueError(
                "OCR_AI_BACKEND=openai_compatible needs OCR_LLM_BASE_URL and OCR_LLM_MODEL."
            )
        return self

    @model_validator(mode="after")
    def validate_production_secret(self) -> Self:
        if self.environment == "production" and self.processing_backend == "development_fake":
            raise ValueError("Development fake processing is disabled in production.")
        if self.environment == "production" and self.ai_backend == "development_fake":
            raise ValueError("The development fake AI is disabled in production.")
        secret = self.session_secret.get_secret_value()
        if self.environment == "production" and (
            secret == DEVELOPMENT_SESSION_SECRET or len(secret) < 32
        ):
            raise ValueError(
                "Production requires a unique session secret of at least 32 characters."
            )
        return self
