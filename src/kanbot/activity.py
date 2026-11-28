"""What's happening now: kanbot-runner's heartbeat, runs and reviews in flight, and a feed.

kanbot-runner posts a heartbeat on every pass. The Activity tab reads GET /api/activity,
which puts that together with active and queued runs (and why each queued one waits),
running reviews, the scheduler's jobs and a feed of recent events. The feed is derived
from the runs, reviews and job_runs tables rather than kept in a log of its own.
"""

import json

from kanbot.agents import seconds_between
from kanbot.db import RESOLVED_STATUSES, now
from kanbot.errors import ApiError
from kanbot.jobs import fetch_jobs

RUNNER = "kanbot-runner"
# The runner checks in every few seconds; this long without a word means it's down.
ALIVE_SECONDS = 30
FEED_LIMIT = 50
INFO_FIELDS = ("max_agents", "interval", "data_dir", "timeout_minutes", "auto_merge")


def record_heartbeat(db, body):
    """kanbot-runner checks in: {"pid": n, "max_agents": n, ...}."""
    if not isinstance(body, dict):
        raise ApiError(400, "Request body must be a JSON object.")
    if unknown := set(body) - {"pid", *INFO_FIELDS}:
        raise ApiError(400, f"Unknown fields: {', '.join(sorted(unknown))}.")
    pid = body.get("pid")
    if pid is not None and type(pid) is not int:
        raise ApiError(400, "pid must be a whole number.")
    info = json.dumps({field: body[field] for field in INFO_FIELDS if field in body})
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO heartbeats (name, pid, info, seen_at) VALUES (:name, :pid, :info, :stamp)"
            " ON CONFLICT (name) DO UPDATE SET pid = :pid, info = :info, seen_at = :stamp",
            {"name": RUNNER, "pid": pid, "info": info, "stamp": now()},
        )
    return {"ok": True}


def runner_status(conn, stamp):
    row = conn.execute("SELECT * FROM heartbeats WHERE name = :name", {"name": RUNNER}).first()
    if row is None:
        return {"alive": False, "seen_at": None, "age_seconds": None, "pid": None}
    try:
        info = json.loads(row["info"] or "{}")
    except ValueError:
        info = {}
    age = round(seconds_between(row["seen_at"], stamp))
    return {
        "alive": age <= ALIVE_SECONDS,
        "seen_at": row["seen_at"],
        "age_seconds": age,
        "pid": row["pid"],
        **{field: info.get(field) for field in INFO_FIELDS},
    }


RUNS = """
    SELECT r.id, r.ticket_id, r.project, r.status, r.branch, r.created_by, r.created_at,
           r.started_at, t.title AS ticket_title, p.max_agents AS project_max_agents,
           p.name IS NOT NULL AS linked
    FROM runs r JOIN tickets t ON t.id = r.ticket_id
    LEFT JOIN projects p ON p.name = r.project
    WHERE r.status IN ('queued', 'running', 'stopping') ORDER BY r.id
"""
REVIEWS = """
    SELECT v.id, v.run_id, v.ticket_id, v.status, v.created_at, v.started_at, r.branch,
           r.project, t.title AS ticket_title
    FROM reviews v JOIN runs r ON r.id = v.run_id JOIN tickets t ON t.id = v.ticket_id
    WHERE v.status IN ('queued', 'running') ORDER BY v.id
"""
WAITING_ON = f"""
    SELECT d.ticket_id, d.depends_on FROM dependencies d JOIN tickets t ON t.id = d.depends_on
    WHERE t.status NOT IN ({", ".join(repr(s) for s in RESOLVED_STATUSES)})
    AND d.ticket_id IN (SELECT ticket_id FROM runs WHERE status = 'queued')
    ORDER BY d.depends_on
"""


def waiting_reasons(runs, reviews, runner, blockers):
    """Why each queued run hasn't started, following kanbot-runner's own order: reviews
    first, then queued runs oldest first, within the runner's and each project's limit."""
    reasons = {}
    limit = runner.get("max_agents")
    busy = [r for r in runs if r["status"] != "queued"]
    used = len(busy) + sum(1 for r in reviews if r["status"] == "running")
    queued_reviews = sum(1 for r in reviews if r["status"] == "queued")
    if limit is not None:
        # Queued reviews take the next free places.
        used = max(used, min(limit, used + queued_reviews))
    for run in (r for r in runs if r["status"] == "queued"):
        in_project = sum(1 for r in busy if r["project"] == run["project"])
        if not runner["alive"]:
            reason = "runner not running"
        elif not run["linked"]:
            reason = "project not linked"
        elif blockers.get(run["ticket_id"]):
            reason = "waits for " + ", ".join(f"#{i}" for i in blockers[run["ticket_id"]])
        elif limit is not None and used >= limit:
            reason = f"runner limit ({limit} at once)"
        elif run["project_max_agents"] == 0:
            reason = "project paused"
        elif in_project >= run["project_max_agents"]:
            reason = f"project limit ({run['project_max_agents']} at once)"
        else:
            reason = "starting"
            used += 1
            busy.append(run)
        reasons[run["id"]] = reason
    return reasons


def feed(conn):
    """Recent events from runs, reviews and job runs, newest first."""
    limit = {"limit": FEED_LIMIT}
    runs = conn.execute(
        "SELECT r.id, r.ticket_id, r.project, r.status, r.branch, r.commits, r.error,"
        " r.created_by, r.created_at, r.started_at, r.ended_at, t.title AS ticket_title"
        " FROM runs r JOIN tickets t ON t.id = r.ticket_id ORDER BY r.id DESC LIMIT :limit",
        limit,
    ).all()
    reviews = conn.execute(
        "SELECT v.id, v.ticket_id, v.status, v.risk, v.verdict, v.outcome, v.ended_at,"
        " v.updated_at, r.branch, r.project, t.title AS ticket_title FROM reviews v"
        " JOIN runs r ON r.id = v.run_id JOIN tickets t ON t.id = v.ticket_id"
        " WHERE v.status IN ('done', 'failed') ORDER BY v.id DESC LIMIT :limit",
        limit,
    ).all()
    # Job runs that did nothing are left out, so the feed isn't a clock.
    jobs = conn.execute(
        "SELECT id, job, status, message, count, ended_at FROM job_runs"
        " WHERE count > 0 OR status = 'error' ORDER BY id DESC LIMIT :limit",
        limit,
    ).all()
    events = []
    # Timestamps are to the second, so within one, later steps of a run come first.
    steps = {"queued": 0, "started": 1}

    def add(at, kind, event, text, row=None):
        if at:
            item = {"at": at, "kind": kind, "event": event, "text": text}
            item["_order"] = (at, steps.get(event, 2) if kind == "run" else 3)
            if row is not None and "ticket_id" in row:
                item.update(
                    ticket_id=row["ticket_id"],
                    ticket_title=row["ticket_title"],
                    project=row["project"],
                )
            events.append(item)

    for run in runs:
        by = f" by {run['created_by']}" if run["created_by"] else ""
        add(run["created_at"], "run", "queued", f"Run {run['id']} queued{by}", run)
        add(run["started_at"], "run", "started", f"Run {run['id']} started on {run['branch']}", run)
        if run["status"] in ("finished", "failed", "stopped"):
            commits = run["commits"] or 0
            made = f", {commits} commit{'s' if commits != 1 else ''}"
            detail = f": {run['error']}" if run["error"] else made
            text = f"Run {run['id']} {run['status']}{detail}"
            add(run["ended_at"], "run", run["status"], text, run)
    outcomes = {
        "merged": "{} merged",
        "pull_request": "Pull request opened for {}",
        "sent_back": "{} sent back",
        "discarded": "{} discarded",
    }
    for review in reviews:
        if review["status"] == "failed":
            text = f"Review of {review['branch']} failed"
            add(review["ended_at"], "review", "failed", text, review)
        else:
            risk = review["risk"] or "high"
            text = f"Review of {review['branch']}: {risk} risk ({review['verdict']})"
            add(review["ended_at"], "review", f"{risk}_risk", text, review)
        if review["outcome"] in outcomes:
            text = outcomes[review["outcome"]].format(review["branch"])
            add(review["updated_at"], "review", review["outcome"], text, review)
    for job in jobs:
        text = f"Job {job['job']}: {job['message'] or job['status']}"
        add(job["ended_at"], "job", job["status"], text)
    events.sort(key=lambda e: e.pop("_order"), reverse=True)
    return events[:FEED_LIMIT]


def activity(db):
    stamp = now()
    with db.connect() as conn:
        runner = runner_status(conn, stamp)
        runs = [dict(row) for row in conn.execute(RUNS).all()]
        reviews = [dict(row) for row in conn.execute(REVIEWS).all()]
        blockers = {}
        for row in conn.execute(WAITING_ON).all():
            blockers.setdefault(row["ticket_id"], []).append(row["depends_on"])
        jobs = fetch_jobs(conn)
        events = feed(conn)
    reasons = waiting_reasons(runs, reviews, runner, blockers)
    for run in runs:
        run["linked"] = bool(run["linked"])
        run["waiting"] = reasons.get(run["id"])
        start = run["started_at"] if run["status"] != "queued" else run["created_at"]
        run["elapsed_seconds"] = round(seconds_between(start, stamp)) if start else None
    for review in reviews:
        start = review["started_at"] or review["created_at"]
        review["elapsed_seconds"] = round(seconds_between(start, stamp))
    return {
        "now": stamp,
        "runner": runner,
        "runs": runs,
        "reviews": reviews,
        "jobs": jobs,
        "feed": events,
    }
