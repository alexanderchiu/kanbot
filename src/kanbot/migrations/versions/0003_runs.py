"""Runs: agent sessions that kanbot-runner starts on tickets

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-28
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

RUN_STATUSES = ("queued", "running", "stopping", "finished", "failed", "stopped")


def one_of(column, values):
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade():
    op.create_table(
        "runs",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("ticket_id", sa.BigInteger, nullable=False),
        sa.Column("project", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("branch", sa.Text),
        sa.Column("worktree", sa.Text),
        sa.Column("session_id", sa.Text),
        sa.Column("pid", sa.Integer),
        sa.Column("log_path", sa.Text),
        sa.Column("commits", sa.Integer),
        sa.Column("summary", sa.Text),
        sa.Column("error", sa.Text),
        sa.Column("created_by", sa.Text),
        sa.Column("created_at", sa.Text, nullable=False),
        sa.Column("started_at", sa.Text),
        sa.Column("ended_at", sa.Text),
        sa.Column("updated_at", sa.Text, nullable=False),
        sa.CheckConstraint(one_of("status", RUN_STATUSES), name="runs_status"),
        sa.Index("runs_ticket", "ticket_id"),
        sqlite_autoincrement=True,
    )


def downgrade():
    op.drop_table("runs")
