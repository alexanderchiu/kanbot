"""Table definitions, matching the latest migration.

Migrations in kanbot/migrations change the real schema; this module describes the result.
Alembic compares against it to draft new migrations (alembic revision --autogenerate).
Queries are plain SQL in each module.
"""

import sqlalchemy as sa

STATUSES = ("follow_up", "in_progress", "in_review", "blocked", "done", "cancelled")
PRIORITIES = ("high", "medium", "low")
# A run is one agent session working on a ticket, started by kanbot-runner.
RUN_STATUSES = ("queued", "running", "stopping", "finished", "failed", "stopped")
# A review is a fresh agent session that reads a finished run's branch, seeing only the
# ticket, and rates the change's risk.
REVIEW_STATUSES = ("queued", "running", "done", "failed")
RISKS = ("low", "high")
OUTCOMES = ("merged", "pull_request", "sent_back", "discarded", "superseded")
# How a scheduled job's run went.
JOB_RESULTS = ("ok", "error")

# As created by the baseline migration. SQLite only treats INTEGER PRIMARY KEY as the row
# ID, and its integers are 64-bit anyway.
Id = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def one_of(column, values):
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


metadata = sa.MetaData()

tickets = sa.Table(
    "tickets",
    metadata,
    sa.Column("id", Id, primary_key=True, autoincrement=True),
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
    # The user let this ticket's agents use the web. Only answering it can set this.
    sa.Column("web_access", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.CheckConstraint(one_of("status", STATUSES), name="tickets_status"),
    sa.CheckConstraint(one_of("priority", PRIORITIES), name="tickets_priority"),
    # Never reuse the IDs of deleted tickets.
    sqlite_autoincrement=True,
)

notes = sa.Table(
    "notes",
    metadata,
    sa.Column("id", Id, primary_key=True, autoincrement=True),
    sa.Column("ticket_id", sa.BigInteger, nullable=False),
    sa.Column("author", sa.Text),
    sa.Column("body", sa.Text, nullable=False),
    sa.Column("created_at", sa.Text, nullable=False),
    sa.Index("notes_ticket", "ticket_id"),
    sqlite_autoincrement=True,
)

dependencies = sa.Table(
    "dependencies",
    metadata,
    sa.Column("ticket_id", sa.BigInteger, primary_key=True),
    sa.Column("depends_on", sa.BigInteger, primary_key=True),
)

history = sa.Table(
    "history",
    metadata,
    sa.Column("id", Id, primary_key=True, autoincrement=True),
    sa.Column("ticket_id", sa.BigInteger, nullable=False),
    sa.Column("actor", sa.Text),
    sa.Column("field", sa.Text, nullable=False),
    sa.Column("old_value", sa.Text),
    sa.Column("new_value", sa.Text),
    sa.Column("at", sa.Text, nullable=False),
    sa.Index("history_ticket", "ticket_id"),
    sqlite_autoincrement=True,
)

agent_sessions = sa.Table(
    "agent_sessions",
    metadata,
    sa.Column("key", sa.Text, primary_key=True),
    sa.Column("session_id", sa.Text, nullable=False),
    sa.Column("agent_id", sa.Text),
    sa.Column("agent_type", sa.Text),
    sa.Column("parent_key", sa.Text),
    sa.Column("model", sa.Text),
    sa.Column("cwd", sa.Text),
    sa.Column("project", sa.Text),
    sa.Column("state", sa.Text, nullable=False),
    sa.Column("state_detail", sa.Text),
    sa.Column("state_since", sa.Text, nullable=False),
    sa.Column("started_at", sa.Text, nullable=False),
    sa.Column("last_event_at", sa.Text, nullable=False),
    sa.Column("ended_at", sa.Text),
    sa.Column("working_since", sa.Text),
    sa.Column("working_seconds", sa.Float, nullable=False, server_default="0"),
    sa.Column("turns", sa.Integer, nullable=False, server_default="0"),
    sa.Column("tool_calls", sa.Integer, nullable=False, server_default="0"),
    sa.Column("last_tool", sa.Text),
    sa.Column("input_tokens", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("output_tokens", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("cache_read_tokens", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("cache_creation_tokens", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("ticket_id", sa.BigInteger),
    sa.Column("state_ts", sa.Float),
    sa.Index("agent_parent", "parent_key"),
)

# Where each project tag's code lives on this machine, for agents run by Kanbot.
projects = sa.Table(
    "projects",
    metadata,
    sa.Column("name", sa.Text, primary_key=True),
    sa.Column("repo_path", sa.Text, nullable=False),
    sa.Column("base_branch", sa.Text, nullable=False),
    sa.Column("max_agents", sa.Integer, nullable=False, server_default="1"),
    sa.Column("allowed_tools", sa.Text, nullable=False, server_default=""),
    sa.Column("created_at", sa.Text, nullable=False),
    sa.Column("updated_at", sa.Text, nullable=False),
    # Whether the scheduler's pickup job queues runs for ready tickets on its own.
    sa.Column("auto_pickup", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.CheckConstraint("max_agents >= 0", name="projects_max_agents"),
)

runs = sa.Table(
    "runs",
    metadata,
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
    # The earlier session this run carries on, after an answer to a blocked ticket.
    sa.Column("resume_session", sa.Text),
    sa.CheckConstraint(one_of("status", RUN_STATUSES), name="runs_status"),
    sa.Index("runs_ticket", "ticket_id"),
    sqlite_autoincrement=True,
)

reviews = sa.Table(
    "reviews",
    metadata,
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

# Recurring jobs that kanbot-runner's scheduler runs, with their settings and last outcome.
jobs = sa.Table(
    "jobs",
    metadata,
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

# Each time a job ran: a short history, pruned to the newest few per job.
job_runs = sa.Table(
    "job_runs",
    metadata,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("job", sa.Text, nullable=False),
    sa.Column("status", sa.Text, nullable=False),
    sa.Column("message", sa.Text),
    # How many tickets the run acted on, so the activity feed can skip idle runs.
    sa.Column("count", sa.Integer, nullable=False, server_default="0"),
    sa.Column("started_at", sa.Text, nullable=False),
    sa.Column("ended_at", sa.Text, nullable=False),
    sa.CheckConstraint(one_of("status", JOB_RESULTS), name="job_runs_status"),
    sa.Index("job_runs_job", "job"),
    sqlite_autoincrement=True,
)

# When each background process, such as kanbot-runner, last checked in.
heartbeats = sa.Table(
    "heartbeats",
    metadata,
    sa.Column("name", sa.Text, primary_key=True),
    sa.Column("pid", sa.Integer),
    sa.Column("info", sa.Text),
    sa.Column("seen_at", sa.Text, nullable=False),
)
