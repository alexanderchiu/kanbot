"""Reviews, and an in_review ticket status

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-28
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

OLD_STATUSES = ("follow_up", "in_progress", "blocked", "done", "cancelled")
NEW_STATUSES = ("follow_up", "in_progress", "in_review", "blocked", "done", "cancelled")
PRIORITIES = ("high", "medium", "low")
REVIEW_STATUSES = ("queued", "running", "done", "failed")


def one_of(column, values):
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def tickets(statuses):
    """The tickets table with the given statuses allowed. Boards from before Alembic have
    an unnamed status check, so the table is rebuilt from this definition rather than
    altered in place."""
    return sa.Table(
        "tickets",
        sa.MetaData(),
        sa.Column(
            "id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            primary_key=True,
            autoincrement=True,
        ),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("description", sa.Text, nullable=False, server_default=""),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("priority", sa.Text, nullable=False),
        sa.Column("project", sa.Text),
        sa.Column("idea", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("created_by", sa.Text),
        sa.Column("assignee", sa.Text),
        sa.Column("position", sa.Integer, nullable=False, server_default="0"),
        sa.Column("created_at", sa.Text, nullable=False),
        sa.Column("updated_at", sa.Text, nullable=False),
        sa.Column("completed_at", sa.Text),
        sa.CheckConstraint(one_of("status", statuses), name="tickets_status"),
        sa.CheckConstraint(one_of("priority", PRIORITIES), name="tickets_priority"),
        sqlite_autoincrement=True,
    )


def rebuild_tickets(statuses):
    bind = op.get_bind()
    # SQLite forgets the highest ID ever used when the table is rebuilt, which would let
    # a deleted ticket's ID be handed out again, so carry it over.
    seq = bind.exec_driver_sql("SELECT seq FROM sqlite_sequence WHERE name = 'tickets'").scalar()
    with op.batch_alter_table(
        "tickets",
        copy_from=tickets(statuses),
        recreate="always",
        table_kwargs={"sqlite_autoincrement": True},
    ):
        pass
    if seq is not None:
        bind.exec_driver_sql(
            "UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name = 'tickets'", (seq,)
        )
        bind.exec_driver_sql(
            "INSERT INTO sqlite_sequence (name, seq) SELECT 'tickets', ?"
            " WHERE NOT EXISTS (SELECT 1 FROM sqlite_sequence WHERE name = 'tickets')",
            (seq,),
        )


def upgrade():
    rebuild_tickets(NEW_STATUSES)
    op.create_table(
        "reviews",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("run_id", sa.Integer, nullable=False, unique=True),
        sa.Column("ticket_id", sa.BigInteger, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("session_id", sa.Text),
        sa.Column("pid", sa.Integer),
        sa.Column("log_path", sa.Text),
        sa.Column("risk", sa.Text),
        sa.Column("verdict", sa.Text),
        sa.Column("summary", sa.Text),
        sa.Column("findings", sa.Text),
        sa.Column("error", sa.Text),
        sa.Column("outcome", sa.Text),
        sa.Column("outcome_detail", sa.Text),
        sa.Column("created_at", sa.Text, nullable=False),
        sa.Column("started_at", sa.Text),
        sa.Column("ended_at", sa.Text),
        sa.Column("updated_at", sa.Text, nullable=False),
        sa.CheckConstraint(one_of("status", REVIEW_STATUSES), name="reviews_status"),
        sa.Index("reviews_ticket", "ticket_id"),
        sqlite_autoincrement=True,
    )


def downgrade():
    op.drop_table("reviews")
    op.execute("UPDATE tickets SET status = 'in_progress' WHERE status = 'in_review'")
    rebuild_tickets(OLD_STATUSES)
