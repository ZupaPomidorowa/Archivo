from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UpdatedAt, UUIDPrimaryKey


class ProcessingJob(UUIDPrimaryKey, UpdatedAt, Base):
    __tablename__ = "processing_jobs"

    workspace_id: Mapped[UUID]
    document_id: Mapped[UUID]
    status: Mapped[str] = mapped_column(String(16), server_default="queued")
    progress: Mapped[int | None] = mapped_column(Integer)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(32))
    error_message: Mapped[str | None] = mapped_column(String(300))
    ocr_languages: Mapped[list[str]] = mapped_column(ARRAY(String(32)), server_default=text("'{}'"))
    # Broker-independent bookkeeping.
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempt_count: Mapped[int] = mapped_column(Integer, server_default="0")
    processing_mode: Mapped[str] = mapped_column(String(24), server_default="external")
    # What the user said the pages contain: "auto" lets the worker decide per page.
    ocr_mode: Mapped[str] = mapped_column(String(16), server_default="auto")
    # Models the uploader allowed when uploading; empty = no limit.
    ocr_models: Mapped[list[str]] = mapped_column(ARRAY(String(32)), server_default=text("'{}'"))
    # LLM models the uploader had chosen, and who uploaded (their OpenRouter key is read when the
    # worker claims the job; the key itself is never copied onto the job).
    llm_models: Mapped[list[str]] = mapped_column(ARRAY(String(32)), server_default=text("'{}'"))
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # Automatic preprocessing (orientation, deskew) the uploader had switched on.
    ocr_preprocess: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    # Worker lease (migration 0007): set exactly while an external job is processing.
    worker_id: Mapped[str | None] = mapped_column(String(64))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    claim_count: Mapped[int] = mapped_column(Integer, server_default="0")

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            name="fk_processing_jobs_workspace_document",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "status IN ('queued', 'processing', 'completed', 'failed')", name="status_allowed"
        ),
        CheckConstraint("progress >= 0 AND progress <= 100", name="progress_range"),
        CheckConstraint("attempt_count >= 0", name="attempt_count_nonnegative"),
        CheckConstraint("claim_count >= 0", name="claim_count_nonnegative"),
        CheckConstraint(
            "(status = 'processing' AND processing_mode = 'external') = "
            "(worker_id IS NOT NULL AND lease_expires_at IS NOT NULL)",
            name="lease_while_processing",
        ),
        CheckConstraint(
            "processing_mode IN ('external', 'development_fake')", name="processing_mode_allowed"
        ),
        CheckConstraint(
            "ocr_mode IN ('auto', 'printed', 'handwritten', 'llm', 'mix')", name="ocr_mode_allowed"
        ),
        CheckConstraint(
            "(status IN ('completed', 'failed')) = (finished_at IS NOT NULL)",
            name="terminal_finish",
        ),
        CheckConstraint(
            "(status = 'failed' AND error_code IS NOT NULL AND error_message IS NOT NULL) OR "
            "(status <> 'failed' AND error_code IS NULL AND error_message IS NULL)",
            name="failure_error",
        ),
        CheckConstraint(
            "error_code IN ('invalid_document', 'ocr_failed', "
            "'queue_unavailable', 'processing_failed')",
            name="error_code_allowed",
        ),
        CheckConstraint("length(btrim(error_message)) > 0", name="error_message_nonblank"),
        CheckConstraint(
            "status <> 'completed' OR (progress IS NOT NULL AND progress = 100)",
            name="completed_progress",
        ),
        CheckConstraint("started_at >= created_at", name="start_after_creation"),
        CheckConstraint("submitted_at >= created_at", name="submission_after_creation"),
        CheckConstraint(
            "finished_at >= coalesce(started_at, created_at)", name="finish_after_start"
        ),
        Index("ix_processing_jobs_workspace_created", "workspace_id", "created_at", "id"),
        Index("ix_processing_jobs_workspace_status", "workspace_id", "status"),
        Index("ix_processing_jobs_workspace_document", "workspace_id", "document_id"),
        Index(
            "ix_processing_jobs_claimable",
            "submitted_at",
            postgresql_where=text("status = 'queued' AND processing_mode = 'external'"),
        ),
        Index(
            "ix_processing_jobs_lease",
            "lease_expires_at",
            postgresql_where=text("status = 'processing'"),
        ),
        Index(
            "uq_processing_jobs_active_document",
            "workspace_id",
            "document_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'processing')"),
        ),
    )
