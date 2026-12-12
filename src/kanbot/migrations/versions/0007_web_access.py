"""Whether the user has let a ticket's agents use the web

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-12
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade():
    # A plain ADD COLUMN: rebuilding tickets would have to carry its ID sequence over.
    op.add_column(
        "tickets",
        sa.Column("web_access", sa.Boolean, nullable=False, server_default=sa.false()),
    )


def downgrade():
    with op.batch_alter_table("tickets", table_kwargs={"sqlite_autoincrement": True}) as batch:
        batch.drop_column("web_access")
