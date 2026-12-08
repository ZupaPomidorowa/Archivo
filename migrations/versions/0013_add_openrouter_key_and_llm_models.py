"""A user's OpenRouter API key (encrypted) and the LLM models chosen for OCR.

Revision ID: 0013
Revises: 0012
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade():
    # Fernet token (app/services/secrets.py); never the plain key.
    op.add_column("users", sa.Column("openrouter_key", sa.Text(), nullable=True))
    op.add_column(
        "users",
        sa.Column("ocr_llm_models", ARRAY(sa.String(32)), server_default="{}", nullable=False),
    )
    op.add_column(
        "processing_jobs",
        sa.Column("llm_models", ARRAY(sa.String(32)), server_default="{}", nullable=False),
    )
    op.add_column("processing_jobs", sa.Column("created_by", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "processing_jobs_created_by_fkey",
        "processing_jobs",
        "users",
        ["created_by"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade():
    op.drop_constraint("processing_jobs_created_by_fkey", "processing_jobs", type_="foreignkey")
    op.drop_column("processing_jobs", "created_by")
    op.drop_column("processing_jobs", "llm_models")
    op.drop_column("users", "ocr_llm_models")
    op.drop_column("users", "openrouter_key")
