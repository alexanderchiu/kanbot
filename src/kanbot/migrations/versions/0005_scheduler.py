"""Scheduled jobs, their history, the runner's heartbeat, and auto pickup per project

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-28
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

JOB_RESULTS = ("ok", "error")


def one_of(column, values):
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade():
    with op.batch_alter_table("projects") as batch:
        batch.add_column(
            sa.Column("auto_pickup", sa.Boolean, nullable=False, server_default=sa.false())
        )
    op.create_table(
        "jobs",
        sa.Column("name", sa.Text, primary_key=True),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("interval_minutes", sa.Integer, nullable=False),
        sa.Column("run_requested", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("last_run_at", sa.Text),
        sa.Column("last_status", sa.Text),
        sa.Column("last_message", sa.Text),
        sa.Column("next_run_at", sa.Text),
        sa.Column("created_at", sa.Text, nullable=False),
        sa.Column("updated_at", sa.Text, nullable=False),
        sa.CheckConstraint("interval_minutes >= 1", name="jobs_interval"),
    )
    op.create_table(
        "job_runs",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("job", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("message", sa.Text),
        sa.Column("count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("started_at", sa.Text, nullable=False),
        sa.Column("ended_at", sa.Text, nullable=False),
        sa.CheckConstraint(one_of("status", JOB_RESULTS), name="job_runs_status"),
        sa.Index("job_runs_job", "job"),
        sqlite_autoincrement=True,
    )
    op.create_table(
        "heartbeats",
        sa.Column("name", sa.Text, primary_key=True),
        sa.Column("pid", sa.Integer),
        sa.Column("info", sa.Text),
        sa.Column("seen_at", sa.Text, nullable=False),
    )


def downgrade():
    op.drop_table("heartbeats")
    op.drop_table("job_runs")
    op.drop_table("jobs")
    with op.batch_alter_table("projects") as batch:
        batch.drop_column("auto_pickup")
