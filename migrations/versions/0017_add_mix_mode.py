"""OCR mode "mix": a local model reads the page first, then the user's Auto-LLM model corrects it.

Revision ID: 0017
Revises: 0016
"""

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_constraint("ocr_mode_allowed", "processing_jobs", type_="check")
    op.create_check_constraint(
        "ocr_mode_allowed",
        "processing_jobs",
        "ocr_mode IN ('auto', 'printed', 'handwritten', 'llm', 'mix')",
    )


def downgrade():
    op.drop_constraint("ocr_mode_allowed", "processing_jobs", type_="check")
    op.execute("UPDATE processing_jobs SET ocr_mode = 'auto' WHERE ocr_mode = 'mix'")
    op.create_check_constraint(
        "ocr_mode_allowed",
        "processing_jobs",
        "ocr_mode IN ('auto', 'printed', 'handwritten', 'llm')",
    )
