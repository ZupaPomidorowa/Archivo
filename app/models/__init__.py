"""PostgreSQL persistence models; importing this module registers all tables for Alembic."""

from app.models.accounts import (
    AuthSession,
    PasswordResetToken,
    User,
    Workspace,
    WorkspaceMembership,
)
from app.models.archive import Document, DocumentPage, DocumentTag, Folder, Tag
from app.models.base import Base
from app.models.chat import ChatMessage, Conversation, MessageCitation
from app.models.processing import ProcessingJob
from app.models.throttling import RateLimitBucket
from app.models.usage import LlmUsage

__all__ = [
    "AuthSession",
    "Base",
    "ChatMessage",
    "Conversation",
    "Document",
    "DocumentPage",
    "DocumentTag",
    "Folder",
    "LlmUsage",
    "MessageCitation",
    "PasswordResetToken",
    "ProcessingJob",
    "RateLimitBucket",
    "Tag",
    "User",
    "Workspace",
    "WorkspaceMembership",
]
