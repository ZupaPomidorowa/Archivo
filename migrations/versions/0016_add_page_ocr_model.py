"""Record the OCR reader that produced each page's text.

Revision ID: 0016
Revises: 0015
"""

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("document_pages", sa.Column("ocr_model", sa.String(100), nullable=True))
    # A recorded confidence belongs to the printed Tesseract path. Older single-page LLM
    # results can be identified from the successful OCR usage call for their processing job.
    op.execute("UPDATE document_pages SET ocr_model = 'tesseract' WHERE confidence IS NOT NULL")
    op.execute(
        """
        UPDATE document_pages AS page
        SET ocr_model = CASE usage.model
            WHEN 'google/gemini-3.5-flash-lite' THEN 'or_gemini_flash'
            WHEN 'google/gemini-2.5-flash' THEN 'or_gemini_flash'
            WHEN 'google/gemini-3.1-pro-preview' THEN 'or_gemini_pro'
            WHEN 'google/gemini-2.5-pro' THEN 'or_gemini_pro'
            WHEN 'openai/gpt-4o-mini' THEN 'or_gpt4o_mini'
            WHEN 'openai/gpt-4o' THEN 'or_gpt4o'
            WHEN 'anthropic/claude-sonnet-4.5' THEN 'or_claude_sonnet'
            WHEN 'anthropic/claude-haiku-4.5' THEN 'or_claude_haiku'
            WHEN 'qwen/qwen2.5-vl-72b-instruct' THEN 'or_qwen_vl'
            ELSE usage.model
        END
        FROM processing_jobs AS job, llm_usage AS usage
        WHERE page.document_id = job.document_id
          AND usage.job_id = job.id
          AND usage.purpose = 'ocr'
          AND page.page_number = 1
          AND page.confidence IS NULL
          AND page.ocr_model IS NULL
          AND (SELECT count(*) FROM document_pages AS all_pages
               WHERE all_pages.document_id = page.document_id) = 1
          AND (SELECT count(*) FROM llm_usage AS all_calls
               WHERE all_calls.job_id = job.id AND all_calls.purpose = 'ocr') = 1
        """
    )


def downgrade():
    op.drop_column("document_pages", "ocr_model")
