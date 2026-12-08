"""Per-job OCR mode: auto-detect, printed, or handwritten pages.

Revision ID: 0009
Revises: 0008
"""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "processing_jobs",
        sa.Column("ocr_mode", sa.String(16), server_default="auto", nullable=False),
    )
    op.create_check_constraint(
        "ocr_mode_allowed", "processing_jobs", "ocr_mode IN ('auto', 'printed', 'handwritten')"
    )


def downgrade():
    op.drop_constraint("ocr_mode_allowed", "processing_jobs", type_="check")
    op.drop_column("processing_jobs", "ocr_mode")
