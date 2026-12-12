"""kanbot-runner's scheduler: runs the board's recurring jobs when they're due.

The board keeps each job's settings and history (see jobs.py). On every pass the runner
asks for the jobs, runs any that are due or were asked to run now, and reports how each
went. The jobs work only through the board's HTTP API, like the rest of the runner:

- checkins: asks the board to add check-in questions to quiet tickets (checkins.py).
- audit: returns kanbot-runner's in-progress tickets that have no run to Follow-up, and
  flags, once, in-progress tickets whose agent session has ended or gone stale.
- ci: files a ticket for a GitHub Actions workflow that fails on a linked project (ci.py).
- pickup: queues runs for ready Follow-up tickets in projects that opted in with
  auto_pickup, no more than the runner's and the project's limits leave room for.
"""

import time
from datetime import UTC, datetime
from urllib.parse import quote

from kanbot.agents import STALE_AFTER_SECONDS
from kanbot.ci import CiWatch

NAME = "kanbot-runner"
AUDIT_PREFIX = "Audit:"
# A ticket the runner touched this recently may be mid-way through a run's start or
# finish, so the audit leaves it for the next pass.
GRACE_SECONDS = 120
MESSAGE_LIMIT = 500


def stamp():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def age_seconds(value):
    then = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    return time.time() - then.timestamp()


def numbers(ids):
    return ", ".join(f"#{i}" for i in ids)


class Scheduler:
    def __init__(self, runner):
        self.runner = runner
        self.board = runner.board

    def run_due(self):
        """Run each job that's due, and report it. Returns the names of the jobs run."""
        ran = []
        for job in self.board.call("GET", "/api/jobs"):
            if not job["due"]:
                continue
            started = stamp()
            action = getattr(self, f"job_{job['name']}", None)
            try:
                if action is None:
                    raise RuntimeError(f"{NAME} doesn't know a job called {job['name']}")
                count, message = action(job)
                status = "ok"
            except Exception as error:
                count, status = 0, "error"
                message = str(error) or type(error).__name__
            self.board.call(
                "POST",
                f"/api/jobs/{job['name']}/runs",
                {
                    "status": status,
                    "message": message[:MESSAGE_LIMIT],
                    "count": count,
                    "started_at": started,
                    "ended_at": stamp(),
                },
            )
            ran.append(job["name"])
        return ran

    def job_checkins(self, job):
        asked = self.board.call("POST", "/api/checkins", {"minutes": job["interval_minutes"]})[
            "asked"
        ]
        if not asked:
            return 0, "Nothing quiet to ask about."
        return len(asked), f"Asked about {numbers(asked)}."

    def job_audit(self, job):
        quiet_for = job["interval_minutes"] * 60
        runs = self.board.call("GET", "/api/runs?status=queued,running,stopping")
        running = {run["ticket_id"] for run in runs}
        sessions = None
        returned, flagged = [], []
        for ticket in self.board.call("GET", "/api/tickets?status=in_progress"):
            if ticket["id"] in running or not ticket["assignee"]:
                continue
            age = age_seconds(ticket["updated_at"])
            if ticket["assignee"] == NAME:
                if age < GRACE_SECONDS:
                    continue
                self.board.note(
                    ticket["id"],
                    f"{AUDIT_PREFIX} no agent run is going on this ticket any more, so it's back"
                    " in Follow-up for another try.",
                )
                self.board.call(
                    "PATCH",
                    f"/api/tickets/{ticket['id']}",
                    {"status": "follow_up", "assignee": None, "actor": NAME},
                )
                returned.append(ticket["id"])
                continue
            if age < quiet_for:
                continue
            if sessions is None:
                sessions = []
                for session in self.board.call("GET", "/api/agents?all=true"):
                    sessions += [session, *session.get("subagents", [])]
            linked = [s for s in sessions if s.get("ticket_id") == ticket["id"]]
            if not linked or any(
                s["state"] != "ended" and s["idle_seconds"] < STALE_AFTER_SECONDS for s in linked
            ):
                continue  # No session to go by, or one is still going.
            last = max(s["last_event_at"] for s in linked)
            notes = self.board.call("GET", f"/api/tickets/{ticket['id']}")["notes"]
            flags = [n for n in notes if n["author"] == NAME and n["body"].startswith(AUDIT_PREFIX)]
            if any(n["created_at"] >= last for n in flags):
                continue  # Already flagged since the session last did anything.
            ended = any(s["state"] == "ended" for s in linked)
            self.board.note(
                ticket["id"],
                f"{AUDIT_PREFIX} @{ticket['assignee']}, the agent session on this ticket"
                f" {'ended' if ended else 'went quiet'} at {last}, and the ticket hasn't changed"
                f" since {ticket['updated_at']}. If nobody is working on it, move it to"
                " follow_up so it can be picked up again.",
            )
            flagged.append(ticket["id"])
        parts = []
        if returned:
            parts.append(f"Returned {numbers(returned)} to Follow-up.")
        if flagged:
            parts.append(f"Flagged {numbers(flagged)}: their agent session ended.")
        return len(returned) + len(flagged), " ".join(parts) or "Nothing to fix."

    def job_ci(self, job):
        return CiWatch(self.board).check(self.runner.projects())

    def job_pickup(self, job):
        from kanbot.runner import BoardError

        projects = [
            p
            for p in self.runner.projects().values()
            if p.get("auto_pickup") and p.get("repo_status") == "ok" and p["max_agents"] > 0
        ]
        if not projects:
            return 0, "No project has auto pickup on."
        runs = self.board.call("GET", "/api/runs?status=queued,running,stopping")
        reviews = self.board.call("GET", "/api/reviews?status=queued,running")
        # Everything queued or going takes a place, so nothing is queued that can't start.
        free = self.runner.max_agents - len(runs) - len(reviews)
        taken = {run["ticket_id"] for run in runs}
        queued = []
        for project in sorted(projects, key=lambda p: p["name"]):
            room = project["max_agents"] - sum(1 for r in runs if r["project"] == project["name"])
            if free <= 0:
                break
            if room <= 0:
                continue
            tickets = self.board.call(
                "GET", f"/api/tickets?project={quote(project['name'])}&ready=true"
            )
            for ticket in tickets:
                if room <= 0 or free <= 0:
                    break
                if ticket["idea"] or ticket["id"] in taken or ticket["blocked_by"]:
                    continue
                if ticket["assignee"] not in (None, NAME):
                    continue  # Someone else has it.
                try:
                    run = self.board.call(
                        "POST", f"/api/tickets/{ticket['id']}/run", {"created_by": NAME}
                    )
                except BoardError as error:
                    if error.status == 409:
                        continue
                    raise
                self.board.note(
                    ticket["id"],
                    f"Queued run {run['id']} automatically: {project['name']} has auto pickup on.",
                )
                queued.append(ticket["id"])
                taken.add(ticket["id"])
                room -= 1
                free -= 1
        if queued:
            return len(queued), f"Queued runs for {numbers(queued)}."
        if free <= 0:
            return 0, "No room: the runner's agents are all busy or queued."
        return 0, "Nothing ready to pick up."
