"""Persist the processing mode so fake results remain identifiable.

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "processing_jobs",
        sa.Column("processing_mode", sa.String(24), nullable=False, server_default="external"),
    )
    op.create_check_constraint(
        op.f("ck_processing_jobs_processing_mode_allowed"),
        "processing_jobs",
        "processing_mode IN ('external', 'development_fake')",
    )


def downgrade():
    op.drop_constraint(
        op.f("ck_processing_jobs_processing_mode_allowed"), "processing_jobs", type_="check"
    )
    op.drop_column("processing_jobs", "processing_mode")
