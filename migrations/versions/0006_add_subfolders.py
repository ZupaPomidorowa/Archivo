"""Nested folders: a parent per folder; names unique among siblings.

Revision ID: 0006
Revises: 0005
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("folders", sa.Column("parent_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_folders_workspace_parent",
        "folders",
        "folders",
        ["workspace_id", "parent_id"],
        ["workspace_id", "id"],
        ondelete="CASCADE",
    )
    op.create_check_constraint(op.f("ck_folders_parent_not_self"), "folders", "parent_id <> id")
    op.drop_index("uq_folders_workspace_name_ci", table_name="folders")
    op.create_index(
        "uq_folders_workspace_parent_name_ci",
        "folders",
        ["workspace_id", "parent_id", sa.text("lower(btrim(name))")],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )
    op.create_index("ix_folders_workspace_parent", "folders", ["workspace_id", "parent_id"])


def downgrade():
    # Flatten first so the old workspace-wide name uniqueness can hold again; duplicate
    # sibling names in different parents would make the downgrade fail, as they should.
    op.execute("UPDATE folders SET parent_id = NULL")
    op.drop_index("ix_folders_workspace_parent", table_name="folders")
    op.drop_index("uq_folders_workspace_parent_name_ci", table_name="folders")
    op.create_index(
        "uq_folders_workspace_name_ci",
        "folders",
        ["workspace_id", sa.text("lower(btrim(name))")],
        unique=True,
    )
    op.drop_constraint(op.f("ck_folders_parent_not_self"), "folders", type_="check")
    op.drop_constraint("fk_folders_workspace_parent", "folders", type_="foreignkey")
    op.drop_column("folders", "parent_id")
