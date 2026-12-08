"""Worker leases: which worker holds a processing job, until when, and how often it was claimed.

Revision ID: 0007
Revises: 0006
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

LEASE_RULE = (
    "(status = 'processing' AND processing_mode = 'external') = "
    "(worker_id IS NOT NULL AND lease_expires_at IS NOT NULL)"
)


def upgrade():
    op.add_column("processing_jobs", sa.Column("worker_id", sa.String(64), nullable=True))
    op.add_column(
        "processing_jobs",
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "processing_jobs",
        sa.Column("claim_count", sa.Integer(), server_default="0", nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_processing_jobs_claim_count_nonnegative"), "processing_jobs", "claim_count >= 0"
    )
    # External jobs never ran before this revision, so no existing row can violate the rule.
    op.create_check_constraint(
        op.f("ck_processing_jobs_lease_while_processing"), "processing_jobs", LEASE_RULE
    )
    op.create_index(
        "ix_processing_jobs_claimable",
        "processing_jobs",
        ["submitted_at"],
        postgresql_where=sa.text("status = 'queued' AND processing_mode = 'external'"),
    )
    op.create_index(
        "ix_processing_jobs_lease",
        "processing_jobs",
        ["lease_expires_at"],
        postgresql_where=sa.text("status = 'processing'"),
    )


def downgrade():
    # Running external jobs lose their lease; put them back in the queue first so the
    # previous revision's rows stay consistent.
    op.execute(
        "UPDATE processing_jobs SET status = 'queued', started_at = NULL, progress = NULL "
        "WHERE status = 'processing' AND processing_mode = 'external'"
    )
    op.drop_index("ix_processing_jobs_lease", table_name="processing_jobs")
    op.drop_index("ix_processing_jobs_claimable", table_name="processing_jobs")
    op.drop_constraint(
        op.f("ck_processing_jobs_lease_while_processing"), "processing_jobs", type_="check"
    )
    op.drop_constraint(
        op.f("ck_processing_jobs_claim_count_nonnegative"), "processing_jobs", type_="check"
    )
    op.drop_column("processing_jobs", "claim_count")
    op.drop_column("processing_jobs", "lease_expires_at")
    op.drop_column("processing_jobs", "worker_id")
