"""Create initial archive schema

Revision ID: 0001
Revises: None
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "email = btrim(email) AND length(email) > 0", name=op.f("ck_users_email_nonblank")
        ),
        sa.CheckConstraint(
            "length(password_hash) > 0", name=op.f("ck_users_password_hash_nonempty")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
    )
    op.create_index("uq_users_email_ci", "users", [sa.literal_column("lower(email)")], unique=True)
    op.create_table(
        "auth_sessions",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "token_hash ~ '^[0-9a-f]{64}$'", name=op.f("ck_auth_sessions_token_hash_sha256")
        ),
        sa.CheckConstraint(
            "expires_at > created_at", name=op.f("ck_auth_sessions_expires_after_creation")
        ),
        sa.CheckConstraint(
            "revoked_at >= created_at", name=op.f("ck_auth_sessions_revoked_after_creation")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_auth_sessions_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_auth_sessions")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_auth_sessions_token_hash")),
    )
    op.create_index("ix_auth_sessions_expires_at", "auth_sessions", ["expires_at"], unique=False)
    op.create_index("ix_auth_sessions_user_id", "auth_sessions", ["user_id"], unique=False)
    op.create_table(
        "password_reset_tokens",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "token_hash ~ '^[0-9a-f]{64}$'", name=op.f("ck_password_reset_tokens_token_hash_sha256")
        ),
        sa.CheckConstraint(
            "consumed_at >= created_at",
            name=op.f("ck_password_reset_tokens_consumed_after_creation"),
        ),
        sa.CheckConstraint(
            "expires_at > created_at", name=op.f("ck_password_reset_tokens_expires_after_creation")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_password_reset_tokens_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_password_reset_tokens")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_password_reset_tokens_token_hash")),
    )
    op.create_index(
        "ix_password_reset_tokens_expires_at", "password_reset_tokens", ["expires_at"], unique=False
    )
    op.create_index(
        "ix_password_reset_tokens_user_id", "password_reset_tokens", ["user_id"], unique=False
    )
    op.create_table(
        "workspaces",
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("personal_owner_id", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("length(btrim(name)) > 0", name=op.f("ck_workspaces_name_nonblank")),
        sa.ForeignKeyConstraint(
            ["personal_owner_id"],
            ["users.id"],
            name=op.f("fk_workspaces_personal_owner_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workspaces")),
        sa.UniqueConstraint("personal_owner_id", name=op.f("uq_workspaces_personal_owner_id")),
    )
    op.create_table(
        "folders",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("length(btrim(name)) > 0", name=op.f("ck_folders_name_nonblank")),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_folders_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_folders")),
        sa.UniqueConstraint("workspace_id", "id", name="uq_folders_workspace_id_id"),
    )
    op.create_index(
        "uq_folders_workspace_name_ci",
        "folders",
        ["workspace_id", sa.literal_column("lower(btrim(name))")],
        unique=True,
    )
    op.create_table(
        "tags",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("length(btrim(name)) > 0", name=op.f("ck_tags_name_nonblank")),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_tags_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tags")),
        sa.UniqueConstraint("workspace_id", "id", name="uq_tags_workspace_id_id"),
    )
    op.create_index(
        "uq_tags_workspace_name_ci",
        "tags",
        ["workspace_id", sa.literal_column("lower(btrim(name))")],
        unique=True,
    )
    op.create_table(
        "workspace_memberships",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(length=16), server_default="member", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "role IN ('owner', 'member')", name=op.f("ck_workspace_memberships_role_allowed")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_workspace_memberships_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_workspace_memberships_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("workspace_id", "user_id", name=op.f("pk_workspace_memberships")),
    )
    op.create_index(
        "ix_workspace_memberships_user_id",
        "workspace_memberships",
        ["user_id", "workspace_id"],
        unique=False,
    )
    op.create_table(
        "conversations",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("title", sa.String(length=255), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "length(btrim(title)) > 0", name=op.f("ck_conversations_title_nonblank")
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "created_by"],
            ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_conversations_workspace_creator",
            ondelete="SET NULL (created_by)",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_conversations_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_conversations")),
        sa.UniqueConstraint("workspace_id", "id", name="uq_conversations_workspace_id_id"),
    )
    op.create_index(
        "ix_conversations_workspace_creator",
        "conversations",
        ["workspace_id", "created_by"],
        unique=False,
    )
    op.create_index(
        "ix_conversations_workspace_updated",
        "conversations",
        ["workspace_id", "updated_at", "id"],
        unique=False,
    )
    op.create_table(
        "documents",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("uploaded_by", sa.Uuid(), nullable=True),
        sa.Column("original_filename", sa.String(length=255), nullable=False),
        sa.Column("media_type", sa.String(length=100), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("original_storage_key", sa.Text(), nullable=False),
        sa.Column("searchable_pdf_storage_key", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="queued", nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("title", sa.String(length=255), nullable=True),
        sa.Column("document_date", sa.Date(), nullable=True),
        sa.Column("document_type", sa.String(length=100), nullable=True),
        sa.Column("folder_id", sa.Uuid(), nullable=True),
        sa.Column(
            "confirmed_metadata",
            postgresql.JSONB(none_as_null=True, astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column(
            "ai_suggestions",
            postgresql.JSONB(none_as_null=True, astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("restore_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(deleted_at IS NULL AND restore_until IS NULL) OR "
            "(deleted_at IS NOT NULL AND restore_until IS NOT NULL "
            "AND restore_until = deleted_at + interval '720 hours')",
            name=op.f("ck_documents_trash_window"),
        ),
        sa.CheckConstraint(
            "content_hash ~ '^[0-9a-f]{64}$'", name=op.f("ck_documents_content_hash_sha256")
        ),
        sa.CheckConstraint(
            "jsonb_typeof(ai_suggestions) = 'object'",
            name=op.f("ck_documents_ai_suggestions_object"),
        ),
        sa.CheckConstraint(
            "jsonb_typeof(confirmed_metadata) = 'object'", name=op.f("ck_documents_metadata_object")
        ),
        sa.CheckConstraint(
            "media_type IN ('application/pdf', 'image/jpeg', 'image/png', "
            "'image/tiff', 'image/webp')",
            name=op.f("ck_documents_media_type_allowed"),
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'processing', 'completed', 'failed')",
            name=op.f("ck_documents_status_allowed"),
        ),
        sa.CheckConstraint(
            "length(btrim(document_type)) > 0", name=op.f("ck_documents_document_type_nonblank")
        ),
        sa.CheckConstraint(
            "length(btrim(original_filename)) > 0", name=op.f("ck_documents_filename_nonblank")
        ),
        sa.CheckConstraint("length(btrim(title)) > 0", name=op.f("ck_documents_title_nonblank")),
        sa.CheckConstraint(
            "length(original_storage_key) > 0", name=op.f("ck_documents_original_key_nonempty")
        ),
        sa.CheckConstraint(
            "length(searchable_pdf_storage_key) > 0",
            name=op.f("ck_documents_searchable_key_nonempty"),
        ),
        sa.CheckConstraint("page_count >= 0", name=op.f("ck_documents_page_count_nonnegative")),
        sa.CheckConstraint("size_bytes > 0", name=op.f("ck_documents_size_positive")),
        sa.ForeignKeyConstraint(
            ["workspace_id", "folder_id"],
            ["folders.workspace_id", "folders.id"],
            name="fk_documents_workspace_folder",
            ondelete="SET NULL (folder_id)",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "uploaded_by"],
            ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_documents_workspace_uploader",
            ondelete="SET NULL (uploaded_by)",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_documents_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_documents")),
        sa.UniqueConstraint("original_storage_key", name=op.f("uq_documents_original_storage_key")),
        sa.UniqueConstraint(
            "searchable_pdf_storage_key", name=op.f("uq_documents_searchable_pdf_storage_key")
        ),
        sa.UniqueConstraint(
            "workspace_id", "content_hash", name="uq_documents_workspace_content_hash"
        ),
        sa.UniqueConstraint("workspace_id", "id", name="uq_documents_workspace_id_id"),
    )
    op.create_index(
        "ix_documents_restore_until",
        "documents",
        ["restore_until"],
        unique=False,
        postgresql_where=sa.text("deleted_at IS NOT NULL"),
    )
    op.create_index(
        "ix_documents_workspace_created",
        "documents",
        ["workspace_id", "created_at", "id"],
        unique=False,
    )
    op.create_index(
        "ix_documents_workspace_date", "documents", ["workspace_id", "document_date"], unique=False
    )
    op.create_index(
        "ix_documents_workspace_folder", "documents", ["workspace_id", "folder_id"], unique=False
    )
    op.create_index(
        "ix_documents_workspace_status", "documents", ["workspace_id", "status"], unique=False
    )
    op.create_index(
        "ix_documents_workspace_trash",
        "documents",
        ["workspace_id", "deleted_at"],
        unique=False,
        postgresql_where=sa.text("deleted_at IS NOT NULL"),
    )
    op.create_index(
        "ix_documents_workspace_type", "documents", ["workspace_id", "document_type"], unique=False
    )
    op.create_index(
        "ix_documents_workspace_uploader",
        "documents",
        ["workspace_id", "uploaded_by"],
        unique=False,
    )
    op.create_table(
        "chat_messages",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("provider", sa.String(length=100), nullable=True),
        sa.Column("model", sa.String(length=200), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("cost_usd", sa.Numeric(precision=20, scale=10), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "cost_usd >= 0 AND cost_usd <> 'NaN'::numeric",
            name=op.f("ck_chat_messages_cost_nonnegative"),
        ),
        sa.CheckConstraint(
            "role IN ('user', 'assistant')", name=op.f("ck_chat_messages_role_allowed")
        ),
        sa.CheckConstraint(
            "input_tokens >= 0", name=op.f("ck_chat_messages_input_tokens_nonnegative")
        ),
        sa.CheckConstraint(
            "length(content) BETWEEN 1 AND 64000", name=op.f("ck_chat_messages_content_length")
        ),
        sa.CheckConstraint(
            "output_tokens >= 0", name=op.f("ck_chat_messages_output_tokens_nonnegative")
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "conversation_id"],
            ["conversations.workspace_id", "conversations.id"],
            name="fk_chat_messages_workspace_conversation",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_chat_messages")),
        sa.UniqueConstraint(
            "workspace_id", "id", "role", name="uq_chat_messages_workspace_id_role"
        ),
    )
    op.create_index(
        "ix_chat_messages_history",
        "chat_messages",
        ["workspace_id", "conversation_id", "created_at", "id"],
        unique=False,
    )
    op.create_table(
        "document_pages",
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("ocr_text", sa.Text(), server_default="", nullable=False),
        sa.Column("corrected_text", sa.Text(), nullable=True),
        sa.Column("language", sa.Text(), nullable=True),
        sa.Column("confidence", sa.Double(), nullable=True),
        sa.Column("revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column(
            "search_vector",
            postgresql.TSVECTOR(),
            sa.Computed(
                "to_tsvector('simple'::regconfig, coalesce(corrected_text, ocr_text))",
                persisted=True,
            ),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "language ~ '^[a-z]{3}(_[a-z]+)?$'", name=op.f("ck_document_pages_language_format")
        ),
        sa.CheckConstraint(
            "confidence >= 0 AND confidence <= 1", name=op.f("ck_document_pages_confidence_range")
        ),
        sa.CheckConstraint(
            "length(corrected_text) <= 1000000",
            name=op.f("ck_document_pages_corrected_text_length"),
        ),
        sa.CheckConstraint(
            "length(ocr_text) <= 1000000", name=op.f("ck_document_pages_ocr_text_length")
        ),
        sa.CheckConstraint("page_number >= 1", name=op.f("ck_document_pages_page_number_positive")),
        sa.CheckConstraint("revision >= 1", name=op.f("ck_document_pages_revision_positive")),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            name="fk_document_pages_workspace_document",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("document_id", "page_number", name=op.f("pk_document_pages")),
        sa.UniqueConstraint(
            "workspace_id",
            "document_id",
            "page_number",
            name="uq_document_pages_workspace_document_page",
        ),
    )
    op.create_index(
        "ix_document_pages_search_vector",
        "document_pages",
        ["search_vector"],
        unique=False,
        postgresql_using="gin",
    )
    op.create_table(
        "document_tags",
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("tag_id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            name="fk_document_tags_workspace_document",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "tag_id"],
            ["tags.workspace_id", "tags.id"],
            name="fk_document_tags_workspace_tag",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("document_id", "tag_id", name=op.f("pk_document_tags")),
    )
    op.create_index(
        "ix_document_tags_workspace_document",
        "document_tags",
        ["workspace_id", "document_id"],
        unique=False,
    )
    op.create_index(
        "ix_document_tags_workspace_tag",
        "document_tags",
        ["workspace_id", "tag_id", "document_id"],
        unique=False,
    )
    op.create_table(
        "processing_jobs",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="queued", nullable=False),
        sa.Column("progress", sa.Integer(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(length=32), nullable=True),
        sa.Column("error_message", sa.String(length=300), nullable=True),
        sa.Column(
            "ocr_languages",
            postgresql.ARRAY(sa.String(length=32)),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempt_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(status = 'failed' AND error_code IS NOT NULL AND error_message IS NOT NULL) OR "
            "(status <> 'failed' AND error_code IS NULL AND error_message IS NULL)",
            name=op.f("ck_processing_jobs_failure_error"),
        ),
        sa.CheckConstraint(
            "(status IN ('completed', 'failed')) = (finished_at IS NOT NULL)",
            name=op.f("ck_processing_jobs_terminal_finish"),
        ),
        sa.CheckConstraint(
            "error_code IN ('invalid_document', 'ocr_failed', "
            "'queue_unavailable', 'processing_failed')",
            name=op.f("ck_processing_jobs_error_code_allowed"),
        ),
        sa.CheckConstraint(
            "status <> 'completed' OR (progress IS NOT NULL AND progress = 100)",
            name=op.f("ck_processing_jobs_completed_progress"),
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'processing', 'completed', 'failed')",
            name=op.f("ck_processing_jobs_status_allowed"),
        ),
        sa.CheckConstraint(
            "attempt_count >= 0", name=op.f("ck_processing_jobs_attempt_count_nonnegative")
        ),
        sa.CheckConstraint(
            "finished_at >= coalesce(started_at, created_at)",
            name=op.f("ck_processing_jobs_finish_after_start"),
        ),
        sa.CheckConstraint(
            "length(btrim(error_message)) > 0",
            name=op.f("ck_processing_jobs_error_message_nonblank"),
        ),
        sa.CheckConstraint(
            "progress >= 0 AND progress <= 100", name=op.f("ck_processing_jobs_progress_range")
        ),
        sa.CheckConstraint(
            "started_at >= created_at", name=op.f("ck_processing_jobs_start_after_creation")
        ),
        sa.CheckConstraint(
            "submitted_at >= created_at", name=op.f("ck_processing_jobs_submission_after_creation")
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            name="fk_processing_jobs_workspace_document",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_processing_jobs")),
    )
    op.create_index(
        "ix_processing_jobs_workspace_created",
        "processing_jobs",
        ["workspace_id", "created_at", "id"],
        unique=False,
    )
    op.create_index(
        "ix_processing_jobs_workspace_document",
        "processing_jobs",
        ["workspace_id", "document_id"],
        unique=False,
    )
    op.create_index(
        "ix_processing_jobs_workspace_status",
        "processing_jobs",
        ["workspace_id", "status"],
        unique=False,
    )
    op.create_index(
        "uq_processing_jobs_active_document",
        "processing_jobs",
        ["workspace_id", "document_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'processing')"),
    )
    op.create_table(
        "message_citations",
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("message_role", sa.String(length=16), server_default="assistant", nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("document_title", sa.String(length=255), nullable=False),
        sa.Column("quote", sa.String(length=2000), nullable=True),
        sa.CheckConstraint(
            "message_role = 'assistant'", name=op.f("ck_message_citations_assistant_only")
        ),
        sa.CheckConstraint(
            "length(btrim(document_title)) > 0",
            name=op.f("ck_message_citations_document_title_nonblank"),
        ),
        sa.CheckConstraint(
            "page_number >= 1", name=op.f("ck_message_citations_page_number_positive")
        ),
        sa.CheckConstraint(
            "position BETWEEN 1 AND 50", name=op.f("ck_message_citations_position_range")
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id", "page_number"],
            [
                "document_pages.workspace_id",
                "document_pages.document_id",
                "document_pages.page_number",
            ],
            name="fk_message_citations_workspace_page",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "message_id", "message_role"],
            ["chat_messages.workspace_id", "chat_messages.id", "chat_messages.role"],
            name="fk_message_citations_workspace_assistant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("message_id", "position", name=op.f("pk_message_citations")),
    )
    op.create_index(
        "ix_message_citations_workspace_message",
        "message_citations",
        ["workspace_id", "message_id", "message_role"],
        unique=False,
    )
    op.create_index(
        "ix_message_citations_workspace_page",
        "message_citations",
        ["workspace_id", "document_id", "page_number"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_message_citations_workspace_page", table_name="message_citations")
    op.drop_index("ix_message_citations_workspace_message", table_name="message_citations")
    op.drop_table("message_citations")
    op.drop_index(
        "uq_processing_jobs_active_document",
        table_name="processing_jobs",
        postgresql_where=sa.text("status IN ('queued', 'processing')"),
    )
    op.drop_index("ix_processing_jobs_workspace_status", table_name="processing_jobs")
    op.drop_index("ix_processing_jobs_workspace_document", table_name="processing_jobs")
    op.drop_index("ix_processing_jobs_workspace_created", table_name="processing_jobs")
    op.drop_table("processing_jobs")
    op.drop_index("ix_document_tags_workspace_tag", table_name="document_tags")
    op.drop_index("ix_document_tags_workspace_document", table_name="document_tags")
    op.drop_table("document_tags")
    op.drop_index(
        "ix_document_pages_search_vector", table_name="document_pages", postgresql_using="gin"
    )
    op.drop_table("document_pages")
    op.drop_index("ix_chat_messages_history", table_name="chat_messages")
    op.drop_table("chat_messages")
    op.drop_index("ix_documents_workspace_uploader", table_name="documents")
    op.drop_index("ix_documents_workspace_type", table_name="documents")
    op.drop_index(
        "ix_documents_workspace_trash",
        table_name="documents",
        postgresql_where=sa.text("deleted_at IS NOT NULL"),
    )
    op.drop_index("ix_documents_workspace_status", table_name="documents")
    op.drop_index("ix_documents_workspace_folder", table_name="documents")
    op.drop_index("ix_documents_workspace_date", table_name="documents")
    op.drop_index("ix_documents_workspace_created", table_name="documents")
    op.drop_index(
        "ix_documents_restore_until",
        table_name="documents",
        postgresql_where=sa.text("deleted_at IS NOT NULL"),
    )
    op.drop_table("documents")
    op.drop_index("ix_conversations_workspace_updated", table_name="conversations")
    op.drop_index("ix_conversations_workspace_creator", table_name="conversations")
    op.drop_table("conversations")
    op.drop_index("ix_workspace_memberships_user_id", table_name="workspace_memberships")
    op.drop_table("workspace_memberships")
    op.drop_index("uq_tags_workspace_name_ci", table_name="tags")
    op.drop_table("tags")
    op.drop_index("uq_folders_workspace_name_ci", table_name="folders")
    op.drop_table("folders")
    op.drop_table("workspaces")
    op.drop_index("ix_password_reset_tokens_user_id", table_name="password_reset_tokens")
    op.drop_index("ix_password_reset_tokens_expires_at", table_name="password_reset_tokens")
    op.drop_table("password_reset_tokens")
    op.drop_index("ix_auth_sessions_user_id", table_name="auth_sessions")
    op.drop_index("ix_auth_sessions_expires_at", table_name="auth_sessions")
    op.drop_table("auth_sessions")
    op.drop_index("uq_users_email_ci", table_name="users")
    op.drop_table("users")
