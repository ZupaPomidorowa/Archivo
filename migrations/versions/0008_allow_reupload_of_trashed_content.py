"""Content hashes are unique among active documents only, so trashed copies don't block re-uploads.

Revision ID: 0008
Revises: 0007
"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

NAME = "uq_documents_workspace_content_hash"


def upgrade():
    op.drop_constraint(NAME, "documents", type_="unique")
    op.create_index(
        NAME,
        "documents",
        ["workspace_id", "content_hash"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )


def downgrade():
    # Fails if a trashed and an active document now share a hash; permanently delete one first.
    op.drop_index(NAME, table_name="documents")
    op.create_unique_constraint(NAME, "documents", ["workspace_id", "content_hash"])
