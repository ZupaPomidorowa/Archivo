"""OCR mode "llm" (read with the user's Auto-LLM model) and the user's Auto-LLM model.

Revision ID: 0015
Revises: 0014
"""

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("auto_llm_model", sa.String(32), nullable=True))
    op.drop_constraint("ocr_mode_allowed", "processing_jobs", type_="check")
    op.create_check_constraint(
        "ocr_mode_allowed",
        "processing_jobs",
        "ocr_mode IN ('auto', 'printed', 'handwritten', 'llm')",
    )


def downgrade():
    op.drop_constraint("ocr_mode_allowed", "processing_jobs", type_="check")
    op.execute("UPDATE processing_jobs SET ocr_mode = 'auto' WHERE ocr_mode = 'llm'")
    op.create_check_constraint(
        "ocr_mode_allowed", "processing_jobs", "ocr_mode IN ('auto', 'printed', 'handwritten')"
    )
    op.drop_column("users", "auto_llm_model")
