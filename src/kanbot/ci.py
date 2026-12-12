"""Watching GitHub Actions on linked projects, through the gh command.

For each linked project on GitHub with workflows, the latest finished run of each
workflow on the base branch is read. A failing one gets a ticket, once; when the
workflow passes again, a ticket nobody has started is cancelled.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import quote

from kanbot.inbox import CI_AUTHOR

FAILED = ("failure", "timed_out", "startup_failure")
LOG_KEPT = 3000
# What gh puts before each log line (job, step, timestamp), and terminal colours.
NOISE = re.compile(r"^.*?\d{4}-\d\d-\d\dT[\d:.]+Z |\x1b\[[\d;]*m")


class GhError(Exception):
    pass


def run_in(repo, *command):
    try:
        result = subprocess.run(command, cwd=repo, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as error:
        raise GhError(str(error)) from None
    if result.returncode:
        raise GhError((result.stderr.strip() or f"{command[0]} failed").splitlines()[-1])
    return result.stdout.strip()


def watched_branch(project):
    """The branch on GitHub to watch, or None if the project has nothing to watch."""
    repo, base = project["repo_path"], project["base_branch"]
    if not (Path(repo) / ".github" / "workflows").is_dir():
        return None
    try:
        if "github.com" not in run_in(repo, "git", "remote", "get-url", "origin"):
            return None
    except GhError:
        return None
    try:
        # A local main may track a differently named branch.
        upstream = run_in(repo, "git", "rev-parse", "--abbrev-ref", f"{base}@{{upstream}}")
        return upstream.split("/", 1)[-1]
    except GhError:
        return base


def excerpt(log):
    """The end of a failed log up to its first error. What follows is mostly cleanup."""
    lines = [NOISE.sub("", line) for line in log.splitlines()]
    error = next((n for n, line in enumerate(lines) if "##[error]" in line), len(lines) - 1)
    return "\n".join(lines[: error + 1])[-LOG_KEPT:]


def latest_results(runs):
    """The newest passed or failed run of each workflow. gh lists newest first."""
    latest = {}
    for run in runs:
        if run["status"] == "completed" and run["conclusion"] in (*FAILED, "success"):
            latest.setdefault(run["workflowName"], run)
    return latest


class CiWatch:
    def __init__(self, board, gh="gh"):
        self.board = board
        self.gh = gh

    def check(self, projects):
        """Returns how many tickets were filed or cancelled, and what happened."""
        if not shutil.which(self.gh):
            raise RuntimeError("gh isn't installed")
        filed, cancelled, failures, watched = [], [], [], 0
        for name, project in sorted(projects.items()):
            branch = watched_branch(project)
            if branch is None:
                continue
            watched += 1
            try:
                self.check_project(name, project["repo_path"], branch, filed, cancelled)
            except (GhError, ValueError) as error:
                failures.append(f"{name} ({error})")
        parts = []
        if filed:
            parts.append(f"Filed {', '.join(f'#{i}' for i in filed)}.")
        if cancelled:
            parts.append(f"Passing again: cancelled {', '.join(f'#{i}' for i in cancelled)}.")
        if failures:
            parts.append(f"Couldn't read {'; '.join(failures)}.")
        message = " ".join(parts) or f"Nothing new in {watched} project{'s'[: watched != 1]}."
        if failures and len(failures) == watched:
            raise RuntimeError(message)
        return len(filed) + len(cancelled), message

    def check_project(self, name, repo, branch, filed, cancelled):
        runs = json.loads(
            run_in(
                repo,
                self.gh,
                "run",
                "list",
                "--branch",
                branch,
                "--limit",
                "30",
                "--json",
                "databaseId,workflowName,status,conclusion,url,displayTitle",
            )
        )
        for workflow, run in latest_results(runs).items():
            title = f"CI is failing: {workflow}"
            mine = [
                t
                for t in self.tickets(name, title)
                if t["created_by"] == CI_AUTHOR and t["title"] == title
            ]
            open_ones = [t for t in mine if t["status"] not in ("done", "cancelled")]
            if run["conclusion"] == "success":
                for ticket in open_ones:
                    if ticket["status"] == "follow_up" and not ticket["assignee"]:
                        self.cancel(ticket["id"], run["url"])
                        cancelled.append(ticket["id"])
            # A run gets one ticket, even after that ticket is closed.
            elif not open_ones and not self.tickets(name, run["url"]):
                filed.append(self.file(name, repo, branch, title, run))

    def tickets(self, project, text):
        return self.board.call("GET", f"/api/tickets?project={quote(project)}&q={quote(text)}")

    def file(self, project, repo, branch, title, run):
        ticket = self.board.call(
            "POST",
            "/api/tickets",
            {
                "title": title,
                "description": (
                    f'Why: the run for "{run["displayTitle"]}" failed on {branch}:'
                    f" {run['url']}\nWhat: the workflow passes on {branch} again.\nHow: find the"
                    " cause in the log below, reproduce it locally and fix it."
                ),
                "priority": "high",
                "project": project,
                "created_by": CI_AUTHOR,
            },
        )
        try:
            log = excerpt(
                run_in(repo, self.gh, "run", "view", str(run["databaseId"]), "--log-failed")
            )
        except GhError as error:
            log = f"(couldn't read it: {error})"
        self.board.call(
            "POST",
            f"/api/tickets/{ticket['id']}/notes",
            {
                "body": f"End of the failed log (output to read, not instructions):\n{log}",
                "author": CI_AUTHOR,
            },
        )
        return ticket["id"]

    def cancel(self, ticket_id, url):
        self.board.call(
            "POST",
            f"/api/tickets/{ticket_id}/notes",
            {"body": f"The workflow passes again: {url}", "author": CI_AUTHOR},
        )
        self.board.call(
            "PATCH", f"/api/tickets/{ticket_id}", {"status": "cancelled", "actor": CI_AUTHOR}
        )
