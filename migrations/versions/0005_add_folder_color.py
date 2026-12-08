"""Add a color to folders, chosen from a fixed palette (Documents page).

Revision ID: 0005
Revises: 0004
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "folders", sa.Column("color", sa.String(16), nullable=False, server_default="olive")
    )
    op.create_check_constraint(
        op.f("ck_folders_color_allowed"),
        "folders",
        "color IN ('olive', 'blue', 'teal', 'amber', 'terracotta', 'plum', 'slate')",
    )


def downgrade():
    op.drop_constraint(op.f("ck_folders_color_allowed"), "folders", type_="check")
    op.drop_column("folders", "color")
