"""kanbot watch: follow an agent run's transcript from the terminal.

It reads GET /api/runs/{id}/transcript, prints the entries, and keeps asking for new ones
until the run ends. Then it prints the command that resumes the session interactively.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

POLL_SECONDS = 2
OUTPUT_LINES = 4
LABELS = {"text": "Claude", "tool": "Tool", "denied": "Refused"}
# ANSI styles per entry kind, used only on a terminal.
STYLES = {"output": "2", "error": "31", "denied": "31", "done": "32", "start": "2;3"}
LABEL_WIDTH = 8


class WatchError(Exception):
    pass


def fetch(url, path):
    try:
        with urllib.request.urlopen(url.rstrip("/") + path, timeout=10) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        try:
            message = json.load(error).get("error", error.reason)
        except ValueError:
            message = error.reason
        raise WatchError(message) from None
    except (urllib.error.URLError, OSError) as error:
        raise WatchError(f"Can't reach Kanbot at {url}: {error}") from None


def latest_run(url, ticket_id):
    runs = fetch(url, f"/api/runs?ticket={ticket_id}")
    if not runs:
        raise WatchError(f"Ticket {ticket_id} has no runs.")
    return runs[0]["id"]


def render(entry, color):
    kind, text = entry["kind"], entry["text"]
    if kind in ("output", "error"):
        lines = text.splitlines() or [""]
        if len(lines) > OUTPUT_LINES:
            lines = [*lines[:OUTPUT_LINES], f"… {len(lines) - OUTPUT_LINES} more lines"]
        text = "\n".join(lines)
    label = LABELS.get(kind, "")
    indent = " " * LABEL_WIDTH
    body = "\n".join(indent + line for line in text.splitlines() or [""])
    if label:
        body = label.ljust(LABEL_WIDTH) + body[LABEL_WIDTH:]
    style = STYLES.get(kind)
    return f"\033[{style}m{body}\033[0m" if color and style else body


def watch(url, run_id, follow=True, out=sys.stdout, sleep=time.sleep):
    color = out.isatty() and "NO_COLOR" not in os.environ
    offset, waiting = 0, False
    while True:
        query = urllib.parse.urlencode({"after": offset})
        data = fetch(url, f"/api/runs/{run_id}/transcript?{query}")
        if offset == 0 and data["skipped"]:
            print(f"… {data['skipped']} earlier entries", file=out)
        for entry in data["entries"]:
            print(render(entry, color), file=out)
        offset = data["offset"]
        if data["status"] == "queued" and not waiting and follow:
            print(f"Waiting for run {run_id} to start…", file=out)
            waiting = True
        out.flush()
        if not (follow and data["active"]):
            break
        sleep(POLL_SECONDS)
    print(f"\nRun {run_id} is {data['status']}.", file=out)
    if data["resume"]:
        lead = "To take over, stop the run, then" if data["active"] else "To continue it,"
        print(f"{lead} run:\n  {data['resume']}", file=out)


def main(args):
    url = args.url
    try:
        run_id = latest_run(url, args.ticket) if args.ticket else args.run
        if run_id is None:
            raise WatchError("Give a run number, or --ticket with a ticket number.")
        watch(url, run_id, follow=not args.no_follow)
    except WatchError as error:
        sys.exit(f"kanbot watch: {error}")
    except KeyboardInterrupt:
        print()
