"""Whether uploads are preprocessed automatically, per user and copied onto each job.

Revision ID: 0011
Revises: 0010
"""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade():
    for table in ("users", "processing_jobs"):
        op.add_column(
            table,
            sa.Column("ocr_preprocess", sa.Boolean(), server_default=sa.true(), nullable=False),
        )


def downgrade():
    op.drop_column("processing_jobs", "ocr_preprocess")
    op.drop_column("users", "ocr_preprocess")
