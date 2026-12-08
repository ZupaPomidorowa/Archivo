from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAt, UpdatedAt, UUIDPrimaryKey


class User(UUIDPrimaryKey, UpdatedAt, Base):
    __tablename__ = "users"

    email: Mapped[str] = mapped_column(String(320))
    display_name: Mapped[str | None] = mapped_column(String(100))
    password_hash: Mapped[str] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    # OCR models the user switched on (app/services/ocr_models.py); NULL = never chose, all on.
    ocr_models: Mapped[list[str] | None] = mapped_column(ARRAY(String(32)))
    # Languages recognized by default; NULL = never chose, every supported language.
    ocr_languages: Mapped[list[str] | None] = mapped_column(ARRAY(String(32)))
    # OpenRouter API key, encrypted (app/services/secrets.py); NULL = none saved. Never returned.
    openrouter_key: Mapped[str | None] = mapped_column(Text)
    # LLM models (app/services/llm_models.py) the user picked for OCR; used only with a key.
    ocr_llm_models: Mapped[list[str]] = mapped_column(
        ARRAY(String(32)), server_default=text("'{}'")
    )
    # The LLM model the "Auto-LLM" upload mode uses (one of ocr_llm_models); NULL = the first.
    auto_llm_model: Mapped[str | None] = mapped_column(String(32))
    # Automatic preprocessing of uploads (orientation, deskew); copied onto each new job.
    ocr_preprocess: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))

    __table_args__ = (
        Index("uq_users_email_ci", func.lower(email), unique=True),
        CheckConstraint("email = btrim(email) AND length(email) > 0", name="email_nonblank"),
        CheckConstraint("length(password_hash) > 0", name="password_hash_nonempty"),
        CheckConstraint("length(btrim(display_name)) > 0", name="display_name_nonblank"),
    )


class AuthSession(UUIDPrimaryKey, CreatedAt, Base):
    __tablename__ = "auth_sessions"

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("token_hash ~ '^[0-9a-f]{64}$'", name="token_hash_sha256"),
        CheckConstraint("expires_at > created_at", name="expires_after_creation"),
        CheckConstraint("revoked_at >= created_at", name="revoked_after_creation"),
        Index("ix_auth_sessions_user_id", "user_id"),
        Index("ix_auth_sessions_expires_at", "expires_at"),
    )


class PasswordResetToken(UUIDPrimaryKey, CreatedAt, Base):
    __tablename__ = "password_reset_tokens"

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("token_hash ~ '^[0-9a-f]{64}$'", name="token_hash_sha256"),
        CheckConstraint("expires_at > created_at", name="expires_after_creation"),
        CheckConstraint("consumed_at >= created_at", name="consumed_after_creation"),
        Index("ix_password_reset_tokens_user_id", "user_id"),
        Index("ix_password_reset_tokens_expires_at", "expires_at"),
    )


class Workspace(UUIDPrimaryKey, CreatedAt, Base):
    __tablename__ = "workspaces"

    name: Mapped[str] = mapped_column(String(100))
    # One personal workspace per user; future shared workspaces can leave this null.
    personal_owner_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), unique=True
    )

    __table_args__ = (CheckConstraint("length(btrim(name)) > 0", name="name_nonblank"),)


class WorkspaceMembership(CreatedAt, Base):
    __tablename__ = "workspace_memberships"

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    role: Mapped[str] = mapped_column(String(16), server_default="member")

    __table_args__ = (
        CheckConstraint("role IN ('owner', 'member')", name="role_allowed"),
        Index("ix_workspace_memberships_user_id", "user_id", "workspace_id"),
    )
