from datetime import date, datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    Double,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAt, UpdatedAt, UUIDPrimaryKey


class Folder(UUIDPrimaryKey, CreatedAt, Base):
    __tablename__ = "folders"

    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(100))
    color: Mapped[str] = mapped_column(String(16), server_default="olive")
    # Null for top-level folders. Deleting a folder deletes its subfolders (documents keep
    # existing: their folder_id is set to null by the documents foreign key).
    parent_id: Mapped[UUID | None] = mapped_column()

    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_folders_workspace_id_id"),
        ForeignKeyConstraint(
            ["workspace_id", "parent_id"],
            ["folders.workspace_id", "folders.id"],
            name="fk_folders_workspace_parent",
            ondelete="CASCADE",
        ),
        # Names are unique among siblings (ignoring case); top level counts as one parent.
        Index(
            "uq_folders_workspace_parent_name_ci",
            workspace_id,
            parent_id,
            func.lower(func.btrim(name)),
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_folders_workspace_parent", "workspace_id", "parent_id"),
        CheckConstraint("parent_id <> id", name="parent_not_self"),
        CheckConstraint("length(btrim(name)) > 0", name="name_nonblank"),
        CheckConstraint(
            "color IN ('olive', 'blue', 'teal', 'amber', 'terracotta', 'plum', 'slate')",
            name="color_allowed",
        ),
    )


class Tag(UUIDPrimaryKey, CreatedAt, Base):
    __tablename__ = "tags"

    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(100))

    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_tags_workspace_id_id"),
        Index("uq_tags_workspace_name_ci", workspace_id, func.lower(func.btrim(name)), unique=True),
        CheckConstraint("length(btrim(name)) > 0", name="name_nonblank"),
    )


class Document(UUIDPrimaryKey, UpdatedAt, Base):
    __tablename__ = "documents"

    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    uploaded_by: Mapped[UUID | None]
    original_filename: Mapped[str] = mapped_column(String(255))
    media_type: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    content_hash: Mapped[str] = mapped_column(String(64))
    original_storage_key: Mapped[str] = mapped_column(Text, unique=True)
    searchable_pdf_storage_key: Mapped[str | None] = mapped_column(Text, unique=True)
    status: Mapped[str] = mapped_column(String(16), server_default="queued")
    page_count: Mapped[int | None] = mapped_column(Integer)
    title: Mapped[str | None] = mapped_column(String(255))
    document_date: Mapped[date | None] = mapped_column(Date)
    document_type: Mapped[str | None] = mapped_column(String(100))
    folder_id: Mapped[UUID | None]
    # "metadata" is reserved by SQLAlchemy. Repositories will project this to API metadata.
    confirmed_metadata: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    ai_suggestions: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    restore_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_documents_workspace_id_id"),
        # Active documents only: a trashed copy does not block uploading the same bytes again.
        Index(
            "uq_documents_workspace_content_hash",
            "workspace_id",
            "content_hash",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        ForeignKeyConstraint(
            ["workspace_id", "folder_id"],
            ["folders.workspace_id", "folders.id"],
            name="fk_documents_workspace_folder",
            ondelete="SET NULL (folder_id)",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "uploaded_by"],
            ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_documents_workspace_uploader",
            ondelete="SET NULL (uploaded_by)",
        ),
        CheckConstraint("length(btrim(original_filename)) > 0", name="filename_nonblank"),
        CheckConstraint("length(original_storage_key) > 0", name="original_key_nonempty"),
        CheckConstraint("length(searchable_pdf_storage_key) > 0", name="searchable_key_nonempty"),
        CheckConstraint("size_bytes > 0", name="size_positive"),
        CheckConstraint("content_hash ~ '^[0-9a-f]{64}$'", name="content_hash_sha256"),
        CheckConstraint(
            "media_type IN ('application/pdf', 'image/jpeg', 'image/png', "
            "'image/tiff', 'image/webp')",
            name="media_type_allowed",
        ),
        CheckConstraint(
            "status IN ('queued', 'processing', 'completed', 'failed')", name="status_allowed"
        ),
        CheckConstraint("page_count >= 0", name="page_count_nonnegative"),
        CheckConstraint("length(btrim(title)) > 0", name="title_nonblank"),
        CheckConstraint("length(btrim(document_type)) > 0", name="document_type_nonblank"),
        CheckConstraint("jsonb_typeof(confirmed_metadata) = 'object'", name="metadata_object"),
        CheckConstraint("jsonb_typeof(ai_suggestions) = 'object'", name="ai_suggestions_object"),
        CheckConstraint(
            "(deleted_at IS NULL AND restore_until IS NULL) OR "
            "(deleted_at IS NOT NULL AND restore_until IS NOT NULL "
            "AND restore_until = deleted_at + interval '720 hours')",
            name="trash_window",
        ),
        Index("ix_documents_workspace_created", "workspace_id", "created_at", "id"),
        Index("ix_documents_workspace_folder", "workspace_id", "folder_id"),
        Index("ix_documents_workspace_uploader", "workspace_id", "uploaded_by"),
        Index("ix_documents_workspace_date", "workspace_id", "document_date"),
        Index("ix_documents_workspace_type", "workspace_id", "document_type"),
        Index("ix_documents_workspace_status", "workspace_id", "status"),
        Index(
            "ix_documents_workspace_trash",
            "workspace_id",
            "deleted_at",
            postgresql_where=text("deleted_at IS NOT NULL"),
        ),
        Index(
            "ix_documents_restore_until",
            "restore_until",
            postgresql_where=text("deleted_at IS NOT NULL"),
        ),
    )


class DocumentTag(Base):
    __tablename__ = "document_tags"

    document_id: Mapped[UUID] = mapped_column(primary_key=True)
    tag_id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            name="fk_document_tags_workspace_document",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "tag_id"],
            ["tags.workspace_id", "tags.id"],
            name="fk_document_tags_workspace_tag",
            ondelete="CASCADE",
        ),
        Index("ix_document_tags_workspace_document", "workspace_id", "document_id"),
        Index("ix_document_tags_workspace_tag", "workspace_id", "tag_id", "document_id"),
    )


class DocumentPage(UpdatedAt, Base):
    __tablename__ = "document_pages"

    document_id: Mapped[UUID] = mapped_column(primary_key=True)
    page_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    workspace_id: Mapped[UUID]
    ocr_text: Mapped[str] = mapped_column(Text, server_default="")
    corrected_text: Mapped[str | None] = mapped_column(Text)
    language: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[float | None] = mapped_column(Double)
    ocr_model: Mapped[str | None] = mapped_column(String(100))
    revision: Mapped[int] = mapped_column(Integer, server_default="1")
    search_vector: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('simple'::regconfig, coalesce(corrected_text, ocr_text))",
            persisted=True,
        ),
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            name="fk_document_pages_workspace_document",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "workspace_id",
            "document_id",
            "page_number",
            name="uq_document_pages_workspace_document_page",
        ),
        CheckConstraint("page_number >= 1", name="page_number_positive"),
        CheckConstraint("revision >= 1", name="revision_positive"),
        CheckConstraint("length(ocr_text) <= 1000000", name="ocr_text_length"),
        CheckConstraint("length(corrected_text) <= 1000000", name="corrected_text_length"),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="confidence_range"),
        CheckConstraint("language ~ '^[a-z]{3}(_[a-z]+)?$'", name="language_format"),
        Index("ix_document_pages_search_vector", "search_vector", postgresql_using="gin"),
    )

    @property
    def effective_text(self) -> str:
        return self.corrected_text if self.corrected_text is not None else self.ocr_text
