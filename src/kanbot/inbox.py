"""What's waiting on the user, and answering it.

GET /api/inbox derives its items from the board, so there's nothing to keep in step:

- question: a blocked ticket that isn't just waiting on another ticket;
- review: an agent's branch that has been reviewed and not yet decided;
- failed: the latest run of a Follow-up ticket failed;
- ci: an open ticket that the CI watch filed;
- unclear: a Follow-up ticket with no project, so no agent knows where to work;
- stale: a ticket left in Follow-up, unchanged, for KANBOT_STALE_DAYS (default 14, 0 off).
  "Do we really need this?" A note keeps it for another round; cancelling drops it.

Answering a blocked ticket adds the answer as a note, returns it to Follow-up and, if
asked, queues a run that carries on the session that asked.
"""

import os

from kanbot.checkins import AUTHOR as CHECKINS
from kanbot.checkins import stamp_before
from kanbot.db import now
from kanbot.errors import ApiError
from kanbot.runs import queue_run
from kanbot.tickets import (
    add_note_row,
    fetch_ticket,
    get_ticket,
    place,
    record_history,
)

CI_AUTHOR = "kanbot-ci"
STALE_DAYS = 14
ANSWERED_BY = "user"
TEXT_LIMIT = 2000
ACTIVE_RUN = "EXISTS (SELECT 1 FROM runs a WHERE a.ticket_id = t.id AND a.status IN ('queued',"
ACTIVE_RUN += " 'running', 'stopping'))"
# Notes that report on work rather than ask for anything.
REPORTS = ("Run ", "Retro:", "Audit:", "Queued run ", "Took the ticket over", "Merged ")

COLUMNS = (
    "t.id AS ticket_id, t.title, t.project, t.updated_at,"
    " EXISTS (SELECT 1 FROM projects p WHERE p.name = t.project) AS linked,"
    f" {ACTIVE_RUN} AS running"
)

BLOCKED = f"""
    SELECT {COLUMNS}, t.description FROM tickets t
    WHERE t.status = 'blocked' AND NOT EXISTS (
        SELECT 1 FROM dependencies d JOIN tickets o ON o.id = d.depends_on
        WHERE d.ticket_id = t.id AND o.status NOT IN ('done', 'cancelled'))
"""

NOTES = """
    SELECT n.id, n.ticket_id, n.author, n.body FROM notes n
    JOIN tickets t ON t.id = n.ticket_id WHERE t.status = 'blocked' ORDER BY n.id
"""

REVIEWS = f"""
    SELECT {COLUMNS}, v.id AS review_id, v.risk, v.verdict, v.summary, v.error,
           COALESCE(v.ended_at, v.created_at) AS since
    FROM reviews v JOIN tickets t ON t.id = v.ticket_id
    WHERE v.outcome IS NULL AND v.status IN ('done', 'failed')
"""

FAILED = f"""
    SELECT {COLUMNS}, r.id AS run_id, r.error, COALESCE(r.ended_at, r.created_at) AS since
    FROM runs r JOIN tickets t ON t.id = r.ticket_id
    WHERE r.status = 'failed' AND t.status = 'follow_up'
      AND r.id = (SELECT max(m.id) FROM runs m WHERE m.ticket_id = t.id)
"""

CI = f"""
    SELECT {COLUMNS}, t.description, t.created_at AS since FROM tickets t
    WHERE t.created_by = :ci AND t.status = 'follow_up'
"""


UNCLEAR = f"""
    SELECT {COLUMNS}, t.created_at AS since FROM tickets t
    WHERE t.status = 'follow_up' AND NOT t.idea AND COALESCE(t.project, '') = ''
"""

STALE = f"""
    SELECT {COLUMNS}, t.idea FROM tickets t
    WHERE t.status = 'follow_up' AND t.updated_at < :cutoff AND NOT EXISTS (
        SELECT 1 FROM dependencies d JOIN tickets o ON o.id = d.depends_on
        WHERE d.ticket_id = t.id AND o.status NOT IN ('done', 'cancelled'))
"""


def stale_days():
    try:
        return max(int(os.environ.get("KANBOT_STALE_DAYS", STALE_DAYS)), 0)
    except ValueError:
        return STALE_DAYS


def question_note(notes):
    """The note that says what's needed: the latest "Blocked:" one, else the latest that
    isn't a check-in or a progress report."""
    asking = [n for n in notes if n["author"] != CHECKINS and not n["body"].startswith(REPORTS)]
    marked = [n for n in asking if n["body"].startswith("Blocked")]
    return (marked or asking or [None])[-1]


def item(kind, key, row, text, since):
    return {
        "kind": kind,
        "key": f"{kind}:{key}",
        "ticket_id": row["ticket_id"],
        "title": row["title"],
        "project": row["project"],
        "text": (text or "")[:TEXT_LIMIT],
        "since": since,
        # Whether an agent can be started on it now.
        "can_run": bool(row["linked"]) and not row["running"],
    }


def inbox(db):
    days = stale_days()
    with db.connect() as conn:
        blocked = conn.execute(BLOCKED).all()
        notes = {}
        for note in conn.execute(NOTES).all():
            notes.setdefault(note["ticket_id"], []).append(note)
        reviews = conn.execute(REVIEWS).all()
        failed = conn.execute(FAILED).all()
        ci = conn.execute(CI, {"ci": CI_AUTHOR}).all()
        unclear = conn.execute(UNCLEAR).all()
        stale = conn.execute(STALE, {"cutoff": stamp_before(days * 24 * 60)}).all() if days else []
    questions = []
    for row in blocked:
        note = question_note(notes.get(row["ticket_id"], []))
        entry = item(
            "question",
            f"{row['ticket_id']}:{note['id'] if note else 0}",
            row,
            note["body"] if note else row["description"],
            row["updated_at"],
        )
        entry["asked_by"] = note["author"] if note else None
        questions.append(entry)
    groups = [
        questions,
        [
            item("review", r["review_id"], r, r["summary"] or r["error"], r["since"])
            | {"risk": r["risk"], "verdict": r["verdict"]}
            for r in reviews
        ],
        [item("failed", r["run_id"], r, r["error"], r["since"]) for r in failed],
        [item("ci", r["ticket_id"], r, r["description"], r["since"]) for r in ci],
        [
            item("unclear", r["ticket_id"], r, "Which project is this for?", r["since"])
            for r in unclear
        ],
    ]
    listed = {i["ticket_id"] for group in groups for i in group}
    groups.append(
        [
            item(
                "stale",
                f"{r['ticket_id']}:{r['updated_at']}",
                r,
                "Do we really need this?",
                r["updated_at"],
            )
            for r in stale
            if r["ticket_id"] not in listed and not r["running"]
        ]
    )
    # Questions first; within a kind, whatever has waited longest.
    return {"items": [i for group in groups for i in sorted(group, key=lambda i: i["since"])]}


def answer(db, ticket_id, body):
    """{"answer": "...", "run": true} on a blocked ticket."""
    if not isinstance(body, dict):
        raise ApiError(400, "Request body must be a JSON object.")
    if unknown := set(body) - {"answer", "run"}:
        raise ApiError(400, f"Unknown fields: {', '.join(sorted(unknown))}.")
    text, run = body.get("answer"), body.get("run", False)
    if not isinstance(text, str) or not text.strip():
        raise ApiError(400, "answer must be a non-empty string.")
    if not isinstance(run, bool):
        raise ApiError(400, "run must be true or false.")
    stamp = now()
    with db.transaction() as conn:
        ticket = fetch_ticket(conn, ticket_id)
        if ticket["status"] != "blocked":
            raise ApiError(409, f"Ticket {ticket_id} isn't blocked.")
        add_note_row(conn, ticket_id, ANSWERED_BY, f"Answer: {text.strip()}", stamp)
        conn.execute(
            "UPDATE tickets SET status = 'follow_up', assignee = NULL, updated_at = :stamp"
            " WHERE id = :id",
            {"stamp": stamp, "id": ticket_id},
        )
        place(conn, ticket_id, "follow_up", ticket["priority"], None)
        record_history(conn, ticket_id, ANSWERED_BY, "status", "blocked", "follow_up", stamp)
        if ticket["assignee"]:
            record_history(
                conn, ticket_id, ANSWERED_BY, "assignee", ticket["assignee"], None, stamp
            )
        queued = None
        if run:
            # Carry on the session that asked, if Kanbot ran it.
            last = conn.execute(
                "SELECT session_id FROM runs WHERE ticket_id = :id AND session_id IS NOT NULL"
                " ORDER BY id DESC LIMIT 1",
                {"id": ticket_id},
            ).first()
            queued = queue_run(conn, ticket_id, ANSWERED_BY, last["session_id"] if last else None)
    return {"ticket": get_ticket(db, ticket_id), "run": queued}
