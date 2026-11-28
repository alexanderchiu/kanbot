import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from backends import SqliteBackend

from kanbot.runner import Board, Runner, alive, final_result
from kanbot.web import make_server

# Stands in for Claude Code. FAKE_MODE picks what it does: commit (default), error,
# silent (exits without a result) or hang.
FAKE_CLAUDE = f"""#!{sys.executable}
import json, os, subprocess, sys, time
args = sys.argv[1:]
session = args[args.index("--session-id") + 1]
mode = os.environ.get("FAKE_MODE", "commit")
print(json.dumps({{"type": "system", "session_id": session}}), flush=True)
if mode == "hang":
    time.sleep(600)
if mode == "silent":
    sys.exit(1)
if mode == "commit":
    with open("work.txt", "a") as f:
        f.write(args[1][:40] + "\\n")
    git = ["git", "-c", "user.name=a", "-c", "user.email=a@example.com"]
    subprocess.run([*git, "add", "work.txt"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "Do the work"], check=True)
print(json.dumps({{"type": "result", "subtype": "success" if mode == "commit" else "error",
                  "is_error": mode != "commit", "result": "Did the work."}}), flush=True)
"""


def make_repo(path):
    path.mkdir(parents=True)
    git = ["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "start"], check=True)
    return path


class RunnerTest(SqliteBackend, unittest.TestCase):
    def setUp(self):
        self.db = self.new_database()
        self.server = make_server(self.db, 0)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.repo = make_repo(self.tmp / "atlas")
        claude = self.tmp / "claude"
        claude.write_text(FAKE_CLAUDE)
        claude.chmod(claude.stat().st_mode | stat.S_IEXEC)
        self.runner = Runner(Board(self.base), self.tmp / "data", str(claude), max_agents=2)
        self.addCleanup(self.kill_children)
        os.environ.pop("FAKE_MODE", None)
        self.call("PUT", "/api/projects/atlas", {"repo_path": str(self.repo)})

    def kill_children(self):
        for child in self.runner.children.values():
            if child.poll() is None:
                child.kill()
                child.wait()

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            with error:
                return error.code, json.load(error)

    def ticket(self, title="Add a thing", project="atlas"):
        return self.call("POST", "/api/tickets", {"title": title, "project": project})[1]["id"]

    def queue(self, ticket_id):
        status, run = self.call("POST", f"/api/tickets/{ticket_id}/run", {})
        self.assertEqual(status, 201, run)
        return run["id"]

    def get_run(self, run_id):
        return self.call("GET", f"/api/runs/{run_id}")[1]

    def wait_for_exit(self):
        for child in list(self.runner.children.values()):
            child.wait(30)

    def test_run_works_on_its_own_branch_and_reports_back(self):
        ticket_id = self.ticket()
        run_id = self.queue(ticket_id)
        self.runner.tick()
        run = self.get_run(run_id)
        self.assertEqual(run["status"], "running")
        self.assertEqual(run["branch"], f"kanbot/{ticket_id}")
        ticket = self.call("GET", f"/api/tickets/{ticket_id}")[1]
        self.assertEqual((ticket["status"], ticket["assignee"]), ("in_progress", "kanbot-runner"))

        self.wait_for_exit()
        self.runner.tick()
        run = self.get_run(run_id)
        self.assertEqual((run["status"], run["commits"]), ("finished", 1), run)
        self.assertEqual(run["summary"], "Did the work.")
        # The work is on the branch only; the base branch and its checkout are untouched.
        log = subprocess.run(
            ["git", "-C", str(self.repo), "log", "--format=%s", f"kanbot/{ticket_id}"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split("\n")
        self.assertEqual(log[0], "Do the work")
        self.assertFalse((self.repo / "work.txt").exists())
        self.assertTrue((Path(run["worktree"]) / "work.txt").exists())
        notes = [n["body"] for n in self.call("GET", f"/api/tickets/{ticket_id}")[1]["notes"]]
        self.assertIn("Run 1 started", notes[0])
        self.assertIn("Run 1 finished: 1 commit on kanbot/1.", notes[1])
        self.assertIn('"type": "result"', self.call("GET", f"/api/runs/{run_id}/log")[1]["log"])

        # A second run on the same ticket reuses its branch and worktree.
        second = self.queue(ticket_id)
        self.runner.tick()
        self.wait_for_exit()
        self.runner.tick()
        self.assertEqual(self.get_run(second)["commits"], 2)

    def test_failed_runs_free_the_ticket(self):
        for mode in ("error", "silent"):
            with self.subTest(mode=mode):
                os.environ["FAKE_MODE"] = mode
                ticket_id = self.ticket(mode)
                run_id = self.queue(ticket_id)
                self.runner.tick()
                self.wait_for_exit()
                self.runner.tick()
                self.assertEqual(self.get_run(run_id)["status"], "failed")
                ticket = self.call("GET", f"/api/tickets/{ticket_id}")[1]
                self.assertEqual((ticket["status"], ticket["assignee"]), ("follow_up", None))

    def test_stopping_a_run(self):
        os.environ["FAKE_MODE"] = "hang"
        run_id = self.queue(self.ticket())
        self.runner.tick()
        self.assertEqual(self.call("PATCH", f"/api/runs/{run_id}", {"status": "stopping"})[0], 200)
        self.runner.tick()  # Sends the signal.
        self.wait_for_exit()
        self.runner.tick()
        self.assertEqual(self.get_run(run_id)["status"], "stopped")
        # A queued run stops at once, with nothing to kill.
        queued = self.queue(self.ticket("other"))
        stopped = self.call("PATCH", f"/api/runs/{queued}", {"status": "stopping"})[1]
        self.assertEqual(stopped["status"], "stopped")

    def test_runs_time_out(self):
        os.environ["FAKE_MODE"] = "hang"
        self.runner.timeout = 0
        run_id = self.queue(self.ticket())
        self.runner.tick()
        self.runner.tick()  # Over time: asks it to stop.
        self.wait_for_exit()
        self.runner.tick()
        run = self.get_run(run_id)
        self.assertEqual((run["status"], run["error"]), ("stopped", "Timed out after 0 minutes."))

    def test_limits_on_agents_at_once(self):
        os.environ["FAKE_MODE"] = "hang"
        runs = [self.queue(self.ticket(str(i))) for i in range(3)]
        self.runner.tick()
        self.assertEqual([self.get_run(r)["status"] for r in runs], ["running", "queued", "queued"])
        self.call("PUT", "/api/projects/atlas", {"max_agents": 2})
        self.runner.tick()
        # Two in the project now; the runner's own limit is also 2.
        self.assertEqual(
            [self.get_run(r)["status"] for r in runs], ["running", "running", "queued"]
        )
        self.call("PUT", "/api/projects/atlas", {"max_agents": 0})
        for run_id in runs[:2]:
            self.call("PATCH", f"/api/runs/{run_id}", {"status": "stopping"})
        self.runner.tick()
        self.wait_for_exit()
        self.runner.tick()
        self.assertEqual(self.get_run(runs[2])["status"], "queued", "0 pauses the project")

    def test_queueing_rules(self):
        unlinked = self.ticket(project="elsewhere")
        status, error = self.call("POST", f"/api/tickets/{unlinked}/run", {})
        self.assertEqual(status, 409)
        self.assertIn("Link the ticket's project", error["error"])
        ticket_id = self.ticket()
        self.queue(ticket_id)
        self.assertEqual(self.call("POST", f"/api/tickets/{ticket_id}/run", {})[0], 409)
        done = self.ticket("done")
        self.call("PATCH", f"/api/tickets/{done}", {"status": "done"})
        self.assertEqual(self.call("POST", f"/api/tickets/{done}/run", {})[0], 409)
        self.assertEqual(self.call("GET", "/api/runs?status=nope")[0], 400)
        self.assertEqual(len(self.call("GET", f"/api/runs?ticket={ticket_id}")[1]), 1)

    def test_runner_restarts_pick_up_running_agents(self):
        os.environ["FAKE_MODE"] = "hang"
        run_id = self.queue(self.ticket())
        self.runner.tick()
        child = next(iter(self.runner.children.values()))
        run = self.get_run(run_id)
        self.assertTrue(alive(run["pid"], run["session_id"]))
        self.assertFalse(alive(run["pid"], "another-session"))
        # A new runner has no child handles, so it goes by process ID.
        fresh = Runner(self.runner.board, self.runner.data_dir, self.runner.claude)
        fresh.tick()
        self.assertEqual(self.get_run(run_id)["status"], "running")
        child.kill()
        child.wait()
        for _ in range(50):
            if not alive(run["pid"], run["session_id"]):
                break
            time.sleep(0.05)
        fresh.tick()
        self.assertEqual(self.get_run(run_id)["status"], "failed")


class FinalResultTest(unittest.TestCase):
    def test_reads_the_last_result_event(self):
        with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as log:
            log.write('{"type": "system"}\nnot json\n{"type": "result", "result": "a"}\n')
            log.write('{"type": "result", "result": "b"}\n')
        self.addCleanup(os.unlink, log.name)
        self.assertEqual(final_result(log.name)["result"], "b")
        self.assertIsNone(final_result("/does/not/exist"))
