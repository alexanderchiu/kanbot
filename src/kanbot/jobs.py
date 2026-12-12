"""Scheduled jobs: their settings and history on the board, run by kanbot-runner.

The board stores each job's interval, whether it's on, when it last ran and how that
went. kanbot-runner's scheduler reads GET /api/jobs on every pass, runs the jobs that
are due, and reports each result with POST /api/jobs/{name}/runs. Nothing runs inside
the board itself, so restarting either service doesn't lose or repeat a job: the next
run time is stored here.
"""

from datetime import UTC, datetime, timedelta

from kanbot.db import now
from kanbot.errors import ApiError
from kanbot.schema import JOB_RESULTS

# The jobs kanbot-runner knows, with what each does and its default interval in minutes.
JOBS = {
    "checkins": {
        "description": "Ask whoever holds an assigned in-progress or blocked ticket that has"
        " been quiet for the interval whether it's still going.",
        "interval_minutes": 60,
    },
    "audit": {
        "description": "Return kanbot-runner's in-progress tickets that have no run to"
        " Follow-up, and flag in-progress tickets whose agent session has ended.",
        "interval_minutes": 30,
    },
    "ci": {
        "description": "File a ticket when a GitHub Actions workflow fails on a linked"
        " project's base branch, and cancel it if nobody started before it passed again."
        " Needs gh, signed in.",
        "interval_minutes": 10,
    },
    "pickup": {
        "description": "Queue agent runs for ready Follow-up tickets in projects with auto"
        " pickup on, as far as the agent limits allow.",
        "interval_minutes": 5,
    },
}
# A new job's first run waits at most this long, so a fresh board doesn't act at once.
FIRST_RUN_MINUTES = 5
HISTORY_KEPT = 20
HISTORY_SHOWN = 5
MAX_INTERVAL = 7 * 24 * 60
MESSAGE_LIMIT = 500
STAMP = "%Y-%m-%dT%H:%M:%SZ"


def parse(stamp):
    return datetime.strptime(stamp, STAMP).replace(tzinfo=UTC)


def later(stamp, minutes):
    return (parse(stamp) + timedelta(minutes=minutes)).strftime(STAMP)


def ensure_jobs(db, checkin_minutes=None):
    """Add any job the board doesn't have yet, with its default settings. Settings
    already stored win, so this is safe on every start. checkin_minutes, from
    --checkin-minutes, is the check-in job's first interval; 0 creates it switched off."""
    stamp = now()
    with db.transaction() as conn:
        for name, spec in JOBS.items():
            minutes, enabled = spec["interval_minutes"], True
            if name == "checkins" and checkin_minutes is not None:
                enabled = checkin_minutes > 0
                minutes = checkin_minutes if checkin_minutes > 0 else minutes
            conn.execute(
                "INSERT INTO jobs (name, enabled, interval_minutes, next_run_at, created_at,"
                " updated_at) VALUES (:name, :enabled, :minutes, :next, :stamp, :stamp)"
                " ON CONFLICT (name) DO NOTHING",
                {
                    "name": name,
                    "enabled": enabled,
                    "minutes": minutes,
                    "next": later(stamp, min(minutes, FIRST_RUN_MINUTES)),
                    "stamp": stamp,
                },
            )


def job_json(row, history, stamp):
    job = dict(row)
    job["enabled"] = bool(job["enabled"])
    job["run_requested"] = bool(job["run_requested"])
    job["description"] = JOBS.get(job["name"], {}).get("description", "")
    job["due"] = job["run_requested"] or (
        job["enabled"] and job["next_run_at"] is not None and job["next_run_at"] <= stamp
    )
    job["history"] = history
    return job


def fetch_jobs(conn, name=None):
    stamp = now()
    where = " WHERE name = :name" if name else ""
    rows = conn.execute(f"SELECT * FROM jobs{where} ORDER BY name", {"name": name}).all()
    runs = conn.execute(
        "SELECT id, job, status, message, count, started_at, ended_at FROM job_runs"
        f"{' WHERE job = :name' if name else ''} ORDER BY id DESC LIMIT :limit",
        {"name": name, "limit": HISTORY_KEPT * max(len(rows), 1)},
    ).all()
    history = {}
    for run in runs:
        history.setdefault(run["job"], [])
        if len(history[run["job"]]) < HISTORY_SHOWN:
            history[run["job"]].append(dict(run))
    order = list(JOBS)
    jobs = [job_json(row, history.get(row["name"], []), stamp) for row in rows]
    jobs.sort(key=lambda j: order.index(j["name"]) if j["name"] in order else len(order))
    return jobs


def list_jobs(db):
    with db.connect() as conn:
        return fetch_jobs(conn)


def get_job(conn, name):
    jobs = fetch_jobs(conn, name)
    if not jobs:
        raise ApiError(404, f"No job named {name}.")
    return jobs[0]


def update_job(db, name, body):
    """Change a job's settings: {"enabled": bool, "interval_minutes": n, "run_now": true}."""
    if not isinstance(body, dict):
        raise ApiError(400, "Request body must be a JSON object.")
    if unknown := set(body) - {"enabled", "interval_minutes", "run_now"}:
        raise ApiError(400, f"Unknown fields: {', '.join(sorted(unknown))}.")
    for field in ("enabled", "run_now"):
        if field in body and not isinstance(body[field], bool):
            raise ApiError(400, f"{field} must be true or false.")
    minutes = body.get("interval_minutes")
    bad = type(minutes) is not int or not 1 <= minutes <= MAX_INTERVAL
    if "interval_minutes" in body and bad:
        raise ApiError(400, f"interval_minutes must be a whole number from 1 to {MAX_INTERVAL}.")
    stamp = now()
    with db.transaction() as conn:
        job = get_job(conn, name)
        changes = {}
        if "enabled" in body:
            changes["enabled"] = body["enabled"]
        if minutes is not None:
            changes["interval_minutes"] = minutes
        if "interval_minutes" in changes or (body.get("enabled") and not job["enabled"]):
            # The next run follows from the last one; a job that's overdue runs straight away.
            interval = changes.get("interval_minutes", job["interval_minutes"])
            changes["next_run_at"] = later(job["last_run_at"] or stamp, interval)
        if body.get("run_now"):
            changes["run_requested"] = True
        if changes:
            assignments = ", ".join(f"{field} = :{field}" for field in changes)
            conn.execute(
                f"UPDATE jobs SET {assignments}, updated_at = :stamp WHERE name = :name",
                {**changes, "stamp": stamp, "name": name},
            )
        return get_job(conn, name)


def record_job_run(db, name, body):
    """kanbot-runner reports one run of a job: {"status": "ok" or "error", "message",
    "count", "started_at", "ended_at"}. Sets the next run one interval later."""
    if not isinstance(body, dict):
        raise ApiError(400, "Request body must be a JSON object.")
    if unknown := set(body) - {"status", "message", "count", "started_at", "ended_at"}:
        raise ApiError(400, f"Unknown fields: {', '.join(sorted(unknown))}.")
    if body.get("status") not in JOB_RESULTS:
        raise ApiError(400, f"status must be one of {', '.join(JOB_RESULTS)}.")
    message = body.get("message")
    if message is not None and not isinstance(message, str):
        raise ApiError(400, "message must be a string.")
    count = body.get("count", 0)
    if type(count) is not int or count < 0:
        raise ApiError(400, "count must be a whole number.")
    stamp = now()
    times = {}
    for field in ("started_at", "ended_at"):
        value = body.get(field, stamp)
        try:
            parse(value)
        except TypeError, ValueError:
            raise ApiError(400, f"{field} must be a UTC timestamp like {stamp}.") from None
        times[field] = value
    message = (message or "")[:MESSAGE_LIMIT]
    with db.transaction() as conn:
        job = get_job(conn, name)
        conn.execute(
            "INSERT INTO job_runs (job, status, message, count, started_at, ended_at)"
            " VALUES (:job, :status, :message, :count, :started_at, :ended_at)",
            {"job": name, "status": body["status"], "message": message, "count": count, **times},
        )
        conn.execute(
            "DELETE FROM job_runs WHERE job = :job AND id NOT IN"
            " (SELECT id FROM job_runs WHERE job = :job ORDER BY id DESC LIMIT :keep)",
            {"job": name, "keep": HISTORY_KEPT},
        )
        conn.execute(
            "UPDATE jobs SET last_run_at = :started, last_status = :status,"
            " last_message = :message, next_run_at = :next, run_requested = :false,"
            " updated_at = :stamp WHERE name = :name",
            {
                "started": times["started_at"],
                "status": body["status"],
                "message": message,
                "next": later(times["ended_at"], job["interval_minutes"]),
                "false": False,
                "stamp": stamp,
                "name": name,
            },
        )
        return get_job(conn, name)
