"""The languages a user wants recognized by default.

Revision ID: 0012
Revises: 0011
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("ocr_languages", ARRAY(sa.String(32)), nullable=True))


def downgrade():
    op.drop_column("users", "ocr_languages")
