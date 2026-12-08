from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAt, UpdatedAt, UUIDPrimaryKey


class Conversation(UUIDPrimaryKey, UpdatedAt, Base):
    __tablename__ = "conversations"

    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    created_by: Mapped[UUID | None]
    title: Mapped[str | None] = mapped_column(String(255))

    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_conversations_workspace_id_id"),
        ForeignKeyConstraint(
            ["workspace_id", "created_by"],
            ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_conversations_workspace_creator",
            ondelete="SET NULL (created_by)",
        ),
        CheckConstraint("length(btrim(title)) > 0", name="title_nonblank"),
        Index("ix_conversations_workspace_updated", "workspace_id", "updated_at", "id"),
        Index("ix_conversations_workspace_creator", "workspace_id", "created_by"),
    )


class ChatMessage(UUIDPrimaryKey, CreatedAt, Base):
    __tablename__ = "chat_messages"

    workspace_id: Mapped[UUID]
    conversation_id: Mapped[UUID]
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)
    provider: Mapped[str | None] = mapped_column(String(100))
    model: Mapped[str | None] = mapped_column(String(200))
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(20, 10))

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "conversation_id"],
            ["conversations.workspace_id", "conversations.id"],
            name="fk_chat_messages_workspace_conversation",
            ondelete="CASCADE",
        ),
        UniqueConstraint("workspace_id", "id", "role", name="uq_chat_messages_workspace_id_role"),
        CheckConstraint("role IN ('user', 'assistant')", name="role_allowed"),
        CheckConstraint("length(content) BETWEEN 1 AND 64000", name="content_length"),
        CheckConstraint("input_tokens >= 0", name="input_tokens_nonnegative"),
        CheckConstraint("output_tokens >= 0", name="output_tokens_nonnegative"),
        CheckConstraint("cost_usd >= 0 AND cost_usd <> 'NaN'::numeric", name="cost_nonnegative"),
        Index("ix_chat_messages_history", "workspace_id", "conversation_id", "created_at", "id"),
    )


class MessageCitation(Base):
    __tablename__ = "message_citations"

    message_id: Mapped[UUID] = mapped_column(primary_key=True)
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    workspace_id: Mapped[UUID]
    # A constrained discriminator allows a composite FK to enforce assistant-only citations.
    message_role: Mapped[str] = mapped_column(String(16), server_default="assistant")
    document_id: Mapped[UUID]
    page_number: Mapped[int] = mapped_column(Integer)
    document_title: Mapped[str] = mapped_column(String(255))
    quote: Mapped[str | None] = mapped_column(String(2000))

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "message_id", "message_role"],
            ["chat_messages.workspace_id", "chat_messages.id", "chat_messages.role"],
            name="fk_message_citations_workspace_assistant",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "document_id", "page_number"],
            [
                "document_pages.workspace_id",
                "document_pages.document_id",
                "document_pages.page_number",
            ],
            name="fk_message_citations_workspace_page",
            ondelete="CASCADE",
        ),
        CheckConstraint("position BETWEEN 1 AND 50", name="position_range"),
        CheckConstraint("message_role = 'assistant'", name="assistant_only"),
        CheckConstraint("page_number >= 1", name="page_number_positive"),
        CheckConstraint("length(btrim(document_title)) > 0", name="document_title_nonblank"),
        Index(
            "ix_message_citations_workspace_message", "workspace_id", "message_id", "message_role"
        ),
        Index("ix_message_citations_workspace_page", "workspace_id", "document_id", "page_number"),
    )
