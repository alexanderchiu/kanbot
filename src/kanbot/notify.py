"""Desktop notifications for new items in the inbox, sent by kanbot-runner.

The runner remembers which items it has announced, so each is announced once, and one
that leaves the inbox and comes back is announced again.
"""

import json
import shutil
import subprocess
from html import escape
from pathlib import Path

# Above this many new items, one summary says so instead of a notification each.
EACH_AT_MOST = 3
HEADINGS = {
    "question": "Question",
    "review": "Review waiting",
    "failed": "Run failed",
    "ci": "CI failing",
    "unclear": "Needs a project",
}


def send(title, body):
    """Show a desktop notification. Quietly does nothing where notify-send can't."""
    command = shutil.which("notify-send")
    if command:
        # The text comes from agents, and some desktops read markup in the body.
        subprocess.run(
            [command, "--app-name=Kanbot", "--", title, escape(body, quote=False)],
            capture_output=True,
            timeout=10,
        )


def announcements(items, seen, url):
    """The (title, body) pairs to show, given the keys already announced (None at first)."""
    stale = [i for i in items if i["kind"] == "stale"]
    waiting = [i for i in items if i["kind"] != "stale"]
    new = [i for i in waiting if seen is None or i["key"] not in seen]
    shown = []
    if new and (seen is None or len(new) > EACH_AT_MOST):
        shown.append((f"{len(waiting)} waiting on you", f"{url}/#inbox"))
    else:
        for item in new:
            heading = HEADINGS.get(item["kind"], "Waiting on you")
            line = item["text"].strip().split("\n")[0][:200]
            shown.append(
                (f"{heading}: #{item['ticket_id']} {item['title']}", f"{line}\n{url}/#inbox")
            )
    # Old tickets aren't urgent, so only their arrival is mentioned, all together.
    fresh = [i for i in stale if seen is None or i["key"] not in seen]
    if fresh:
        shown.append(
            (
                "Do we really need these?",
                f"{len(fresh)} old ticket{'s' if len(fresh) != 1 else ''} in Follow-up."
                f"\n{url}/#inbox",
            )
        )
    return shown


class Notifier:
    def __init__(self, board, data_dir, send=send):
        self.board = board
        self.path = Path(data_dir) / "notified.json"
        self.send = send

    def run(self):
        items = self.board.call("GET", "/api/inbox")["items"]
        try:
            seen = set(json.loads(self.path.read_text()))
        except OSError, ValueError:
            seen = None
        keys = {i["key"] for i in items}
        if keys == seen:
            return
        # Remember first: a failing notifier mustn't repeat itself every few seconds.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(sorted(keys)))
        for title, body in announcements(items, seen, self.board.url):
            self.send(title, body)
