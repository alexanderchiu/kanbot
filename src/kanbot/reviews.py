"""Reviews of agent branches, and what the user does with them.

When a run finishes with commits, kanbot-runner starts a review: a fresh agent session
that sees only the ticket and the branch, and rates the change low or high risk. The
Reviews tab shows each reviewed branch as a diff, and the user decides:

- merge: merge the branch into the project's base branch, here on this machine;
- pull_request: push the branch and open a GitHub pull request for a human review;
- sent_back: return the ticket to Follow-up with the findings, keeping the branch, and
  queue a new run that carries on from it, merging in the base branch first;
- discarded: delete the branch and its worktree.

A newer run on the same ticket marks an older, undecided review as superseded.
"""

import json
import subprocess
from pathlib import Path

from kanbot.db import now
from kanbot.errors import ApiError
from kanbot.schema import REVIEW_STATUSES, RISKS
from kanbot.tickets import record_history

DIFF_LIMIT = 400 * 1024
RUNNER_FIELDS = (
    "status",
    "session_id",
    "pid",
    "log_path",
    "risk",
    "verdict",
    "summary",
    "findings",
    "error",
    "started_at",
    "ended_at",
)
ACTIONS = ("merge", "pull_request", "send_back", "discard")
NAME = "kanbot"

SELECT = """
    SELECT v.*, r.branch, r.worktree, r.project, r.commits, r.summary AS run_summary,
           t.title AS ticket_title, t.status AS ticket_status, p.repo_path, p.base_branch
    FROM reviews v
    JOIN runs r ON r.id = v.run_id
    JOIN tickets t ON t.id = v.ticket_id
    LEFT JOIN projects p ON p.name = r.project
"""


def decode(row):
    review = dict(row)
    try:
        review["findings"] = json.loads(review["findings"]) if review["findings"] else []
    except ValueError:
        review["findings"] = []
    # High-risk changes are the ones the user is asked to look at.
    review["flagged"] = review["status"] in ("done", "failed") and review["risk"] != "low"
    return review


def fetch_review(conn, review_id):
    row = conn.execute(f"{SELECT} WHERE v.id = :id", {"id": review_id}).first()
    if row is None:
        raise ApiError(404, f"No review {review_id}.")
    return decode(row)


def queue_review(db, run_id):
    """Queue a review of a finished run's branch. Called by kanbot-runner."""
    stamp = now()
    with db.transaction() as conn:
        run = conn.execute("SELECT * FROM runs WHERE id = :id", {"id": run_id}).first()
        if run is None:
            raise ApiError(404, f"No run {run_id}.")
        if run["status"] != "finished" or not run["commits"]:
            raise ApiError(409, f"Run {run_id} has no finished work to review.")
        existing = conn.execute("SELECT id FROM reviews WHERE run_id = :id", {"id": run_id}).first()
        if existing:
            return fetch_review(conn, existing["id"])
        # A newer run's branch replaces what an older, undecided review looked at.
        conn.execute(
            "UPDATE reviews SET outcome = 'superseded', updated_at = :stamp"
            " WHERE ticket_id = :ticket AND outcome IS NULL",
            {"ticket": run["ticket_id"], "stamp": stamp},
        )
        review_id = conn.scalar(
            "INSERT INTO reviews (run_id, ticket_id, status, created_at, updated_at)"
            " VALUES (:run, :ticket, 'queued', :stamp, :stamp) RETURNING id",
            {"run": run_id, "ticket": run["ticket_id"], "stamp": stamp},
        )
        return fetch_review(conn, review_id)


def list_reviews(db, params):
    where, args = [], {}
    if "status" in params:
        statuses = params["status"].split(",")
        if unknown := set(statuses) - set(REVIEW_STATUSES):
            raise ApiError(400, f"Unknown review status: {', '.join(sorted(unknown))}.")
        where.append(f"v.status IN ({', '.join(f':s{i}' for i in range(len(statuses)))})")
        args.update({f"s{i}": s for i, s in enumerate(statuses)})
    if params.get("open") == "true":
        # Waiting on the user: reviewed or being reviewed, with nothing decided yet.
        where.append("v.outcome IS NULL")
    if "ticket" in params:
        if not params["ticket"].isdigit():
            raise ApiError(400, "ticket must be a ticket number.")
        where.append("v.ticket_id = :ticket")
        args["ticket"] = int(params["ticket"])
    clause = f" WHERE {' AND '.join(where)}" if where else ""
    with db.connect() as conn:
        rows = conn.execute(f"{SELECT}{clause} ORDER BY v.id DESC LIMIT 200", args).all()
    reviews = [decode(row) for row in rows]
    # Flagged first, then newest.
    reviews.sort(key=lambda r: (not (r["flagged"] and r["outcome"] is None), -r["id"]))
    return reviews


def get_review(db, review_id):
    with db.connect() as conn:
        return fetch_review(conn, review_id)


def update_review(db, review_id, body):
    """Record kanbot-runner's progress on a review."""
    if not isinstance(body, dict):
        raise ApiError(400, "Request body must be a JSON object.")
    if unknown := set(body) - set(RUNNER_FIELDS):
        raise ApiError(400, f"Unknown fields: {', '.join(sorted(unknown))}.")
    if "status" in body and body["status"] not in REVIEW_STATUSES:
        raise ApiError(400, f"status must be one of {', '.join(REVIEW_STATUSES)}.")
    if body.get("risk") is not None and body["risk"] not in RISKS:
        raise ApiError(400, f"risk must be one of {', '.join(RISKS)}.")
    if "findings" in body and body["findings"] is not None:
        if not isinstance(body["findings"], list):
            raise ApiError(400, "findings must be a list.")
        body = {**body, "findings": json.dumps(body["findings"])}
    if body.get("pid") is not None and type(body["pid"]) is not int:
        raise ApiError(400, "pid must be a whole number.")
    with db.transaction() as conn:
        fetch_review(conn, review_id)
        if body:
            assignments = ", ".join(f"{field} = :{field}" for field in body)
            conn.execute(
                f"UPDATE reviews SET {assignments}, updated_at = :stamp WHERE id = :id",
                {**body, "stamp": now(), "id": review_id},
            )
        return fetch_review(conn, review_id)


def git(repo, *args, check=True):
    result = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=120
    )
    if check and result.returncode:
        message = (result.stderr or result.stdout).strip()
        raise ApiError(409, f"git {args[0]} failed: {message}")
    return result


def review_diff(db, review_id):
    """The branch's changes against the base branch, as a unified diff."""
    review = get_review(db, review_id)
    repo, base, branch = review["repo_path"], review["base_branch"], review["branch"]
    if not repo or not Path(repo).is_dir():
        raise ApiError(409, f"Project {review['project']} isn't linked to a repository.")
    if git(
        repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False
    ).returncode:
        return {"id": review_id, "diff": "", "stat": "", "truncated": False, "gone": True}
    diff = git(repo, "diff", "--no-color", f"{base}...{branch}").stdout
    stat = git(repo, "diff", "--stat", "--no-color", f"{base}...{branch}").stdout
    log = git(repo, "log", "--format=%h %s", f"{base}..{branch}").stdout
    truncated = len(diff) > DIFF_LIMIT
    return {
        "id": review_id,
        "diff": diff[:DIFF_LIMIT],
        "stat": stat,
        "log": log,
        "truncated": truncated,
        "gone": False,
    }


def set_ticket(conn, ticket_id, status, actor, stamp, assignee=False):
    current = conn.execute(
        "SELECT status, assignee FROM tickets WHERE id = :id", {"id": ticket_id}
    ).first()
    sets, params = ["status = :status", "updated_at = :stamp"], {"status": status, "stamp": stamp}
    sets.append("completed_at = :stamp" if status == "done" else "completed_at = NULL")
    if assignee is not False:
        sets.append("assignee = :assignee")
        params["assignee"] = assignee
    conn.execute(
        f"UPDATE tickets SET {', '.join(sets)} WHERE id = :id", {**params, "id": ticket_id}
    )
    if current["status"] != status:
        record_history(conn, ticket_id, actor, "status", current["status"], status, stamp)
    if assignee is not False and current["assignee"] != assignee:
        record_history(conn, ticket_id, actor, "assignee", current["assignee"], assignee, stamp)


def add_note(conn, ticket_id, body, stamp):
    conn.execute(
        "INSERT INTO notes (ticket_id, author, body, created_at)"
        " VALUES (:id, :author, :body, :stamp)",
        {"id": ticket_id, "author": NAME, "body": body, "stamp": stamp},
    )


def remove_branch(repo, worktree, branch):
    if worktree and Path(worktree).exists():
        git(repo, "worktree", "remove", "--force", worktree, check=False)
    git(repo, "worktree", "prune", check=False)
    git(repo, "branch", "-D", branch, check=False)


def merge(review):
    """Merge the branch into the base branch without disturbing the user's checkout."""
    repo, base, branch = review["repo_path"], review["base_branch"], review["branch"]
    current = git(repo, "symbolic-ref", "--quiet", "--short", "HEAD", check=False).stdout.strip()
    if current == base:
        if git(repo, "status", "--porcelain", "--untracked-files=no").stdout.strip():
            raise ApiError(
                409, f"{repo} has uncommitted changes on {base}. Commit or stash them first."
            )
        message = f"Merge {branch}: {review['ticket_title']}\n\nTicket #{review['ticket_id']}."
        result = git(repo, "merge", "--no-ff", "-m", message, branch, check=False)
        if result.returncode:
            conflicts = git(repo, "diff", "--name-only", "--diff-filter=U", check=False)
            git(repo, "merge", "--abort", check=False)
            if conflicts.stdout.strip():
                raise ApiError(
                    409, f"{branch} doesn't merge cleanly into {base}. Send it back to be redone."
                )
            output = (result.stderr or result.stdout).strip()
            raise ApiError(409, f"Merging {branch} into {base} failed: {output}")
        return git(repo, "rev-parse", "--short", "HEAD").stdout.strip()
    # The base branch isn't checked out here, so only a fast-forward can move it safely.
    if git(repo, "merge-base", "--is-ancestor", base, branch, check=False).returncode:
        raise ApiError(
            409,
            f"{base} has moved on since {branch} started, and isn't checked out in {repo}."
            f" Check out {base} there to merge, or send the ticket back.",
        )
    old = git(repo, "rev-parse", f"refs/heads/{base}").stdout.strip()
    new = git(repo, "rev-parse", f"refs/heads/{branch}").stdout.strip()
    git(repo, "update-ref", f"refs/heads/{base}", new, old)
    return new[:7]


def pull_request(review):
    repo, base, branch = review["repo_path"], review["base_branch"], review["branch"]
    if not git(repo, "remote", check=False).stdout.split():
        raise ApiError(409, f"{repo} has no remote to open a pull request on.")
    git(repo, "push", "-u", "origin", branch)
    body = f"Ticket #{review['ticket_id']}: {review['ticket_title']}\n\n"
    if review["summary"]:
        body += f"Agent review ({review['risk']} risk): {review['summary']}\n"
    try:
        result = subprocess.run(
            [
                "gh",
                "pr",
                "create",
                "--base",
                base,
                "--head",
                branch,
                "--title",
                review["ticket_title"],
                "--body",
                body,
            ],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=120,
        )
    except OSError:
        raise ApiError(409, f"Pushed {branch}, but the gh command isn't installed.") from None
    if result.returncode:
        raise ApiError(409, f"Pushed {branch}, but gh pr create failed: {result.stderr.strip()}")
    return result.stdout.strip().splitlines()[-1]


def decide(db, review_id, body):
    """Act on a reviewed branch: merge, pull_request, send_back or discard."""
    action = body.get("action") if isinstance(body, dict) else None
    actor = body.get("actor") if isinstance(body, dict) else None
    actor = actor if isinstance(actor, str) and actor.strip() else "user"
    if action not in ACTIONS:
        raise ApiError(400, f"action must be one of {', '.join(ACTIONS)}.")
    review = get_review(db, review_id)
    if review["outcome"]:
        raise ApiError(409, f"Review {review_id} was already decided: {review['outcome']}.")
    if review["status"] not in ("done", "failed") and action in ("merge", "pull_request"):
        raise ApiError(409, "Wait for the review to finish first.")
    if not review["repo_path"]:
        raise ApiError(409, f"Project {review['project']} isn't linked to a repository.")
    ticket_id, branch = review["ticket_id"], review["branch"]
    stamp = now()

    if action == "merge":
        detail = merge(review)
        remove_branch(review["repo_path"], review["worktree"], branch)
        outcome, status, note = (
            "merged",
            "done",
            f"Merged {branch} into {review['base_branch']} ({detail}).",
        )
    elif action == "pull_request":
        detail = pull_request(review)
        outcome, status, note = (
            "pull_request",
            None,
            f"Opened a pull request for {branch}: {detail}",
        )
    elif action == "send_back":
        detail = None
        findings = "\n".join(
            f"- {f.get('issue', f)}" if isinstance(f, dict) else f"- {f}"
            for f in review["findings"]
        )
        note = (
            f"Sent back from review. {branch} is kept, and a new run is queued to carry on"
            f" from it, with {review['base_branch']} merged in first."
        )
        if findings:
            note += f"\nReview findings:\n{findings}"
        outcome, status = "sent_back", "follow_up"
    else:
        remove_branch(review["repo_path"], review["worktree"], branch)
        outcome, status, detail, note = "discarded", "follow_up", None, f"Discarded {branch}."

    with db.transaction() as conn:
        conn.execute(
            "UPDATE reviews SET outcome = :outcome, outcome_detail = :detail, updated_at = :stamp"
            " WHERE id = :id",
            {"outcome": outcome, "detail": detail, "stamp": stamp, "id": review_id},
        )
        if status:
            # A ticket going back to Follow-up is free for the next run or person.
            assignee = None if status == "follow_up" else False
            set_ticket(conn, ticket_id, status, actor, stamp, assignee)
        add_note(conn, ticket_id, note, stamp)
        if outcome == "sent_back":
            queue_rerun(conn, ticket_id, review["project"], actor, review_id, stamp)
        return fetch_review(conn, review_id)


def queue_rerun(conn, ticket_id, project, actor, review_id, stamp):
    """Queue the run a sent-back ticket gets, unless one is already queued or going."""
    if conn.execute(
        "SELECT 1 FROM runs WHERE ticket_id = :id AND status IN ('queued', 'running', 'stopping')",
        {"id": ticket_id},
    ).first():
        return
    run_id = conn.scalar(
        "INSERT INTO runs (ticket_id, project, status, created_by, created_at, updated_at)"
        " VALUES (:ticket, :project, 'queued', :by, :stamp, :stamp) RETURNING id",
        {"ticket": ticket_id, "project": project, "by": actor, "stamp": stamp},
    )
    conn.execute(
        "UPDATE reviews SET outcome_detail = :detail WHERE id = :id",
        {"detail": f"Run {run_id} queued to redo it.", "id": review_id},
    )
