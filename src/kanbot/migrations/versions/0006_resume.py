"""The session a run carries on, for answers to a blocked ticket

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-12
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("runs") as batch:
        batch.add_column(sa.Column("resume_session", sa.Text))


def downgrade():
    with op.batch_alter_table("runs") as batch:
        batch.drop_column("resume_session")
