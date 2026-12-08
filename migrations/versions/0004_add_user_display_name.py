"""Add an optional display name to users (profile in Settings and the account menu).

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("display_name", sa.String(100), nullable=True))
    op.create_check_constraint(
        op.f("ck_users_display_name_nonblank"), "users", "length(btrim(display_name)) > 0"
    )


def downgrade():
    op.drop_constraint(op.f("ck_users_display_name_nonblank"), "users", type_="check")
    op.drop_column("users", "display_name")
