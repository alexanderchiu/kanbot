"""Runs: agent sessions that kanbot-runner starts on tickets.

The board only records runs. Pressing Run queues one; kanbot-runner, a separate process
on this machine, picks it up, works in a git worktree on its own local branch, and
reports back through PATCH /api/runs/{id}. Nothing is pushed or merged by a run.
"""

import shlex
from pathlib import Path

from kanbot.db import now
from kanbot.errors import ApiError
from kanbot.schema import RUN_STATUSES
from kanbot.tickets import fetch_ticket
from kanbot.transcript import read_transcript

ACTIVE = ("queued", "running", "stopping")
# Fields kanbot-runner reports as a run goes along.
RUNNER_FIELDS = (
    "status",
    "branch",
    "worktree",
    "session_id",
    "pid",
    "log_path",
    "commits",
    "summary",
    "error",
    "started_at",
    "ended_at",
)
LOG_TAIL_BYTES = 64 * 1024

SELECT = (
    "SELECT r.*, t.title AS ticket_title, t.status AS ticket_status"
    " FROM runs r JOIN tickets t ON t.id = r.ticket_id"
)


def fetch_run(conn, run_id):
    row = conn.execute(f"{SELECT} WHERE r.id = :id", {"id": run_id}).first()
    if row is None:
        raise ApiError(404, f"No run {run_id}.")
    return dict(row)


def start_run(db, ticket_id, body):
    """Queue a run of an agent on a ticket. The ticket's project must be linked."""
    body = body if isinstance(body, dict) else {}
    if unknown := set(body) - {"created_by"}:
        raise ApiError(400, f"Unknown fields: {', '.join(sorted(unknown))}.")
    created_by = body.get("created_by")
    if created_by is not None and not isinstance(created_by, str):
        raise ApiError(400, "created_by must be a string.")
    with db.transaction() as conn:
        return queue_run(conn, ticket_id, created_by)


def queue_run(conn, ticket_id, created_by, resume_session=None):
    """Queue a run within a transaction. resume_session carries on an earlier one."""
    stamp = now()
    ticket = fetch_ticket(conn, ticket_id)
    if ticket["status"] in ("done", "cancelled"):
        raise ApiError(409, f"Ticket {ticket_id} is {ticket['status']}.")
    project = ticket["project"]
    linked = (
        project
        and conn.execute("SELECT 1 FROM projects WHERE name = :name", {"name": project}).first()
    )
    if not linked:
        raise ApiError(
            409, f"Link the ticket's project ({project or 'none'}) to a repository first."
        )
    active = conn.execute(
        "SELECT id FROM runs WHERE ticket_id = :id AND status IN ('queued', 'running', 'stopping')",
        {"id": ticket_id},
    ).first()
    if active:
        raise ApiError(409, f"Ticket {ticket_id} already has run {active['id']} going.")
    run_id = conn.scalar(
        "INSERT INTO runs (ticket_id, project, status, created_by, resume_session, created_at,"
        " updated_at) VALUES (:ticket, :project, 'queued', :by, :resume, :stamp, :stamp)"
        " RETURNING id",
        {
            "ticket": ticket_id,
            "project": project,
            "by": created_by,
            "resume": resume_session,
            "stamp": stamp,
        },
    )
    return fetch_run(conn, run_id)


def list_runs(db, params):
    where, args = [], {}
    if "status" in params:
        statuses = params["status"].split(",")
        if unknown := set(statuses) - set(RUN_STATUSES):
            raise ApiError(400, f"Unknown run status: {', '.join(sorted(unknown))}.")
        names = [f":s{i}" for i in range(len(statuses))]
        where.append(f"r.status IN ({', '.join(names)})")
        args.update({f"s{i}": status for i, status in enumerate(statuses)})
    if "ticket" in params:
        if not params["ticket"].isdigit():
            raise ApiError(400, "ticket must be a ticket number.")
        where.append("r.ticket_id = :ticket")
        args["ticket"] = int(params["ticket"])
    if "project" in params:
        where.append("r.project = :project")
        args["project"] = params["project"]
    clause = f" WHERE {' AND '.join(where)}" if where else ""
    with db.connect() as conn:
        rows = conn.execute(f"{SELECT}{clause} ORDER BY r.id DESC LIMIT 200", args).all()
    return [dict(row) for row in rows]


def get_run(db, run_id):
    with db.connect() as conn:
        return fetch_run(conn, run_id)


def update_run(db, run_id, body):
    """Record the runner's progress, or ask for a run to stop ({"status": "stopping"})."""
    if not isinstance(body, dict):
        raise ApiError(400, "Request body must be a JSON object.")
    if unknown := set(body) - set(RUNNER_FIELDS):
        raise ApiError(400, f"Unknown fields: {', '.join(sorted(unknown))}.")
    if "status" in body and body["status"] not in RUN_STATUSES:
        raise ApiError(400, f"status must be one of {', '.join(RUN_STATUSES)}.")
    for field in ("pid", "commits"):
        if body.get(field) is not None and type(body[field]) is not int:
            raise ApiError(400, f"{field} must be a whole number.")
    for field in set(body) - {"status", "pid", "commits"}:
        if body[field] is not None and not isinstance(body[field], str):
            raise ApiError(400, f"{field} must be a string.")
    with db.transaction() as conn:
        run = fetch_run(conn, run_id)
        if body.get("status") == "stopping" and run["status"] == "queued":
            # Nothing has started, so there's nothing for the runner to stop.
            body = {**body, "status": "stopped", "ended_at": now()}
        elif body.get("status") == "stopping" and run["status"] not in ACTIVE:
            raise ApiError(409, f"Run {run_id} has already {run['status']}.")
        if body:
            assignments = ", ".join(f"{field} = :{field}" for field in body)
            conn.execute(
                f"UPDATE runs SET {assignments}, updated_at = :stamp WHERE id = :id",
                {**body, "stamp": now(), "id": run_id},
            )
        return fetch_run(conn, run_id)


def run_log(db, run_id):
    """The end of a run's log: Claude Code's stream-json output."""
    run = get_run(db, run_id)
    path = Path(run["log_path"]) if run["log_path"] else None
    if path is None or not path.is_file():
        return {"id": run_id, "log": "", "truncated": False}
    size = path.stat().st_size
    with path.open("rb") as log:
        log.seek(max(0, size - LOG_TAIL_BYTES))
        data = log.read().decode("utf-8", "replace")
    return {"id": run_id, "log": data, "truncated": size > LOG_TAIL_BYTES}


def resume_command(run):
    """The shell command that continues a run's session interactively, or None once the
    worktree is gone (merging or discarding the branch removes it)."""
    if not (run["worktree"] and run["session_id"] and Path(run["worktree"]).is_dir()):
        return None
    return f"cd {shlex.quote(run['worktree'])} && claude --resume {shlex.quote(run['session_id'])}"


def run_transcript(db, run_id, params):
    """A run's log as readable entries, from byte offset `after` (default the start)."""
    after = params.get("after", "0")
    if not after.isdigit():
        raise ApiError(400, "after must be a byte offset.")
    run = get_run(db, run_id)
    path = Path(run["log_path"]) if run["log_path"] else None
    size = path.stat().st_size if path and path.is_file() else 0
    # A log shorter than the offset was replaced, so read the new one from the start.
    after = int(after) if int(after) <= size else 0
    return {
        "id": run_id,
        "status": run["status"],
        "active": run["status"] in ACTIVE,
        "resume": resume_command(run),
        **read_transcript(path, after),
    }
