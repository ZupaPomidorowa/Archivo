"""Which OCR models a user allows, copied onto each job at upload time.

Revision ID: 0010
Revises: 0009
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("ocr_models", ARRAY(sa.String(32)), nullable=True))
    op.add_column(
        "processing_jobs",
        sa.Column("ocr_models", ARRAY(sa.String(32)), server_default="{}", nullable=False),
    )


def downgrade():
    op.drop_column("processing_jobs", "ocr_models")
    op.drop_column("users", "ocr_models")
