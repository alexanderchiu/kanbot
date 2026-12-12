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
session = args[args.index("--resume" if "--resume" in args else "--session-id") + 1]
mode = os.environ.get("FAKE_MODE", "commit")
print(json.dumps({{"type": "system", "session_id": session, "prompt": args[1]}}), flush=True)
if args[1].startswith("Review a change"):
    risk = os.environ.get("FAKE_RISK", "low")
    verdict = "no verdict" if risk == "none" else "Looks fine. ```json\\n" + json.dumps(
        {{"risk": risk, "verdict": "approve", "summary": "Small and correct.",
          "findings": [{{"severity": "low", "file": "work.txt", "issue": "Nit."}}]}}) + "\\n```"
    print(json.dumps({{"type": "result", "subtype": "success", "is_error": False,
                      "result": verdict}}), flush=True)
    sys.exit(0)
if args[1].startswith("/retro"):
    if os.environ.get("FAKE_RETRO") == "hang":
        time.sleep(600)
    os.makedirs("learnings", exist_ok=True)
    with open("learnings/testing.md", "a") as f:
        f.write("- A lesson.\\n")
    git = ["git", "-c", "user.name=a", "-c", "user.email=a@example.com"]
    subprocess.run([*git, "add", "learnings"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "Record learnings"], check=True)
    print(json.dumps({{"type": "result", "subtype": "success", "is_error": False,
                      "result": "Add a lint step."}}), flush=True)
    sys.exit(0)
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


class RunnerBase(SqliteBackend, unittest.TestCase):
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
        self.runner = Runner(
            Board(self.base),
            self.tmp / "data",
            str(claude),
            max_agents=2,
            auto_merge=False,
            retro=False,
        )
        self.addCleanup(self.kill_children)
        os.environ.pop("FAKE_MODE", None)
        os.environ.pop("FAKE_RETRO", None)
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


class RunnerTest(RunnerBase):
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
        transcript = self.call("GET", f"/api/runs/{run_id}/transcript")[1]
        self.assertEqual(
            transcript["entries"][-1], {"kind": "done", "text": "Session finished: Did the work."}
        )
        self.assertFalse(transcript["active"])
        self.assertIn(f"claude --resume {run['session_id']}", transcript["resume"])
        self.assertTrue(transcript["resume"].startswith(f"cd {run['worktree']} && "))
        again = self.call("GET", f"/api/runs/{run_id}/transcript?after={transcript['offset']}")
        self.assertEqual(again[1]["entries"], [])
        self.assertEqual(self.call("GET", f"/api/runs/{run_id}/transcript?after=x")[0], 400)

        # A second run on the same ticket reuses its branch and worktree.
        second = self.queue(ticket_id)
        self.runner.tick()
        self.wait_for_exit()
        self.runner.tick()
        self.assertEqual(self.get_run(second)["commits"], 2)

    def finish_run(self, run_id):
        """Tick until the run ends, including its retro."""
        for _ in range(3):
            self.runner.tick()
            self.wait_for_exit()
            if self.get_run(run_id)["status"] != "running":
                return self.get_run(run_id)
        self.fail("The run didn't end.")

    def notes(self, ticket_id):
        return [n["body"] for n in self.call("GET", f"/api/tickets/{ticket_id}")[1]["notes"]]

    def test_retro_records_learnings_on_the_branch_before_review(self):
        self.runner.retro = True
        ticket_id = self.ticket()
        run = self.finish_run(self.queue(ticket_id))
        self.assertEqual((run["status"], run["commits"]), ("finished", 2), run)
        self.assertEqual(run["summary"], "Did the work.")
        self.assertTrue((Path(run["worktree"]) / "learnings" / "testing.md").exists())
        self.assertIn("Retro:\nAdd a lint step.", self.notes(ticket_id))
        self.assertEqual(self.call("GET", f"/api/tickets/{ticket_id}")[1]["status"], "in_review")

    def test_an_overlong_retro_is_cut_off_without_failing_the_run(self):
        self.runner.retro = True
        os.environ["FAKE_RETRO"] = "hang"
        ticket_id = self.ticket()
        run_id = self.queue(ticket_id)
        self.runner.tick()
        self.wait_for_exit()
        self.runner.tick()  # Starts the retro.
        self.assertEqual(self.get_run(run_id)["status"], "running")
        self.runner.timeout = -3600
        self.runner.tick()  # Over time: stops it.
        self.wait_for_exit()
        self.runner.tick()
        run = self.get_run(run_id)
        self.assertEqual((run["status"], run["commits"]), ("finished", 1), run)
        self.assertTrue(any("retro didn't finish" in n for n in self.notes(ticket_id)))

    def test_no_retro_for_a_failed_run(self):
        self.runner.retro = True
        os.environ["FAKE_MODE"] = "error"
        run_id = self.queue(self.ticket())
        self.assertEqual(self.finish_run(run_id)["status"], "failed")
        self.assertFalse(list((self.tmp / "data" / "runs").glob("*.retro.log")))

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


class ReviewTest(RunnerBase):
    """After a run with commits: a blind review, then the user's decision."""

    def finished_run(self, title="Add a thing"):
        ticket_id = self.ticket(title)
        run_id = self.queue(ticket_id)
        self.runner.tick()
        self.wait_for_exit()
        self.runner.tick()  # Run finished: ticket to in_review, review queued and started.
        self.wait_for_exit()
        self.runner.tick()  # Review finished.
        [review] = self.call("GET", f"/api/reviews?ticket={ticket_id}")[1]
        return ticket_id, run_id, review

    def ticket_status(self, ticket_id):
        return self.call("GET", f"/api/tickets/{ticket_id}")[1]["status"]

    def test_low_risk_review_then_merge(self):
        ticket_id, _, review = self.finished_run()
        self.assertEqual(self.ticket_status(ticket_id), "in_review")
        self.assertEqual(
            (review["status"], review["risk"], review["flagged"]), ("done", "low", False)
        )
        self.assertEqual(review["findings"][0]["file"], "work.txt")
        # The reviewer saw only the ticket.
        log = Path(review["log_path"]).read_text()
        self.assertIn('"type": "result"', log)

        diff = self.call("GET", f"/api/reviews/{review['id']}/diff")[1]
        self.assertIn("+++ b/work.txt", diff["diff"])
        self.assertIn("Do the work", diff["log"])

        status, decided = self.call(
            "POST", f"/api/reviews/{review['id']}/decision", {"action": "merge"}
        )
        self.assertEqual(status, 200, decided)
        self.assertEqual(decided["outcome"], "merged")
        self.assertEqual(self.ticket_status(ticket_id), "done")
        # Merged into main, which is checked out here, and the branch and worktree are gone.
        self.assertTrue((self.repo / "work.txt").exists())
        branches = subprocess.run(
            ["git", "-C", str(self.repo), "branch"], capture_output=True, text=True
        ).stdout
        self.assertNotIn("kanbot/", branches)
        self.assertFalse(Path(review["worktree"]).exists())
        again = self.call("POST", f"/api/reviews/{review['id']}/decision", {"action": "merge"})
        self.assertEqual(again[0], 409)

    def test_high_risk_and_failed_reviews_are_flagged(self):
        for risk in ("high", "none"):
            with self.subTest(risk=risk):
                os.environ["FAKE_RISK"] = risk
                self.addCleanup(os.environ.pop, "FAKE_RISK", None)
                _, _, review = self.finished_run(risk)
                self.assertTrue(review["flagged"])
                self.assertEqual(review["risk"], "high")
                if risk == "none":
                    self.assertEqual(review["status"], "failed")
        open_reviews = self.call("GET", "/api/reviews?open=true")[1]
        self.assertEqual(len(open_reviews), 2)

    def test_send_back_keeps_the_branch_for_the_next_run(self):
        ticket_id, _, review = self.finished_run()
        decided = self.call(
            "POST", f"/api/reviews/{review['id']}/decision", {"action": "send_back"}
        )[1]
        self.assertEqual(decided["outcome"], "sent_back")
        ticket = self.call("GET", f"/api/tickets/{ticket_id}")[1]
        self.assertEqual((ticket["status"], ticket["assignee"]), ("follow_up", None))
        self.assertIn("Review findings:\n- Nit.", ticket["notes"][-1]["body"])
        # Sending back queues the next run straight away.
        [second] = [
            r["id"] for r in self.call("GET", f"/api/runs?ticket={ticket_id}&status=queued")[1]
        ]
        self.assertEqual(decided["outcome_detail"], f"Run {second} queued to redo it.")
        self.runner.tick()
        self.wait_for_exit()
        self.runner.tick()
        self.assertEqual(self.get_run(second)["commits"], 2)

    def test_discard_deletes_the_branch(self):
        ticket_id, _, review = self.finished_run()
        self.call("POST", f"/api/reviews/{review['id']}/decision", {"action": "discard"})
        branches = subprocess.run(
            ["git", "-C", str(self.repo), "branch"], capture_output=True, text=True
        ).stdout
        self.assertNotIn("kanbot/", branches)
        self.assertFalse((self.repo / "work.txt").exists())
        self.assertEqual(self.ticket_status(ticket_id), "follow_up")
        self.assertTrue(self.call("GET", f"/api/reviews/{review['id']}/diff")[1]["gone"])

    def test_merge_refuses_a_dirty_checkout_and_fast_forwards_elsewhere(self):
        _, _, review = self.finished_run()
        (self.repo / "tracked.txt").write_text("x")
        git = ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run([*git, "add", "tracked.txt"], check=True)
        status, error = self.call(
            "POST", f"/api/reviews/{review['id']}/decision", {"action": "merge"}
        )
        self.assertEqual(status, 409)
        self.assertIn("uncommitted changes", error["error"])
        subprocess.run([*git, "reset", "-q", "HEAD", "tracked.txt"], check=True)
        # With another branch checked out, main can only be fast-forwarded.
        subprocess.run([*git, "switch", "-q", "-c", "mine"], check=True)
        status, decided = self.call(
            "POST", f"/api/reviews/{review['id']}/decision", {"action": "merge"}
        )
        self.assertEqual((status, decided["outcome"]), (200, "merged"))
        log = subprocess.run([*git, "log", "--format=%s", "main"], capture_output=True, text=True)
        self.assertEqual(log.stdout.split("\n")[0], "Do the work")

    def test_pull_request_needs_a_remote(self):
        _, _, review = self.finished_run()
        status, error = self.call(
            "POST", f"/api/reviews/{review['id']}/decision", {"action": "pull_request"}
        )
        self.assertEqual(status, 409)
        self.assertIn("no remote", error["error"])
        bad = self.call("POST", f"/api/reviews/{review['id']}/decision", {"action": "yolo"})
        self.assertEqual(bad[0], 400)


class ParseReviewTest(unittest.TestCase):
    def test_reads_the_closing_json_and_defaults_to_high_risk(self):
        from kanbot.runner import parse_review

        block = '{"risk": "low", "verdict": "approve", "summary": "ok", "findings": []}'
        text = f"Fine.\n```json\n{block}\n```"
        self.assertEqual(parse_review(text)["risk"], "low")
        self.assertEqual(parse_review('{"risk": "medium"}')["risk"], "high")
        self.assertEqual(
            parse_review('{"risk": "low", "verdict": "ship it"}')["verdict"], "changes"
        )
        self.assertIsNone(parse_review("no json here"))
        self.assertIsNone(parse_review(None))


class SupersedeTest(RunnerBase):
    def test_a_newer_run_supersedes_an_undecided_review(self):
        ticket_id = self.ticket()
        for _ in range(2):
            self.queue(ticket_id)
            self.runner.tick()
            self.wait_for_exit()
            self.runner.tick()
            self.wait_for_exit()
            self.runner.tick()
        older, newer = sorted(
            self.call("GET", f"/api/reviews?ticket={ticket_id}")[1], key=lambda r: r["id"]
        )
        self.assertEqual((older["outcome"], newer["outcome"]), ("superseded", None))
        self.assertEqual(len(self.call("GET", "/api/reviews?open=true")[1]), 1)


class CommandTest(unittest.TestCase):
    def test_permission_rules_with_spaces_reach_claude_whole(self):
        from kanbot.runner import claude_command

        project = {"allowed_tools": "Bash(uv run pytest:*)\nBash(uv run ruff:*)"}
        command = claude_command("claude", "p", "s", project, "http://127.0.0.1:8787", 7)
        tools = command[command.index("--allowedTools") + 1 :]
        self.assertIn("Bash(uv run pytest:*)", tools)
        self.assertIn("Bash(uv run ruff:*)", tools)
        self.assertIn("Bash(curl -s http://127.0.0.1:8787/api/tickets/7/notes:*)", tools)
        self.assertIn("Bash(curl -s -X PATCH http://127.0.0.1:8787/api/tickets/7:*)", tools)
        self.assertFalse([t for t in tools if t.count("(") != t.count(")")])


class AutoMergeTest(RunnerBase):
    def setUp(self):
        super().setUp()
        self.runner.auto_merge = True

    def finish(self):
        ticket_id = self.ticket()
        self.queue(ticket_id)
        for _ in range(3):
            self.runner.tick()
            self.wait_for_exit()
        return ticket_id

    def test_low_risk_approved_work_is_merged_without_asking(self):
        ticket_id = self.finish()
        [review] = self.call("GET", f"/api/reviews?ticket={ticket_id}")[1]
        self.assertEqual(review["outcome"], "merged")
        ticket = self.call("GET", f"/api/tickets/{ticket_id}")[1]
        self.assertEqual(ticket["status"], "done")
        self.assertTrue((self.repo / "work.txt").exists())
        changes = [h for h in ticket["history"] if h["field"] == "status"]
        self.assertEqual(changes[0]["actor"], "kanbot-runner")

    def test_high_risk_waits_and_a_failed_merge_is_explained(self):
        os.environ["FAKE_RISK"] = "high"
        self.addCleanup(os.environ.pop, "FAKE_RISK", None)
        ticket_id = self.finish()
        [review] = self.call("GET", f"/api/reviews?ticket={ticket_id}")[1]
        self.assertIsNone(review["outcome"])
        os.environ["FAKE_RISK"] = "low"
        # Uncommitted work in the checkout stops a merge.
        (self.repo / "mine.txt").write_text("x")
        subprocess.run(["git", "-C", str(self.repo), "add", "mine.txt"], check=True)
        other = self.finish()
        [review] = self.call("GET", f"/api/reviews?ticket={other}")[1]
        self.assertIsNone(review["outcome"])
        notes = self.call("GET", f"/api/tickets/{other}")[1]["notes"]
        self.assertIn("Couldn't merge kanbot/", notes[-1]["body"])


class TakeOverTest(RunnerBase):
    def test_a_run_takes_over_an_assigned_ticket_but_not_one_in_progress(self):
        ticket_id = self.ticket()
        self.call("POST", f"/api/tickets/{ticket_id}/claim", {"assignee": "someone"})
        run_id = self.queue(ticket_id)
        self.runner.tick()
        self.assertEqual(self.get_run(run_id)["status"], "running")
        ticket = self.call("GET", f"/api/tickets/{ticket_id}")[1]
        self.assertEqual(ticket["assignee"], "kanbot-runner")
        self.assertIn("Took the ticket over from someone", ticket["notes"][0]["body"])
        self.wait_for_exit()

        busy = self.ticket("busy")
        self.call("PATCH", f"/api/tickets/{busy}", {"status": "in_progress", "assignee": "ana"})
        busy_run = self.queue(busy)
        self.runner.tick()
        run = self.get_run(busy_run)
        self.assertEqual(
            (run["status"], run["error"]), ("failed", "ana is working on it (In progress).")
        )

    def test_prompts_list_the_allowed_commands(self):
        from kanbot.runner import prompt, review_command, review_prompt

        project = {
            "name": "atlas",
            "base_branch": "main",
            "allowed_tools": "Read\nBash(uv run pytest:*)",
        }
        ticket = {"id": 1, "title": "T", "priority": "low", "description": "", "notes": []}
        self.assertIn("    uv run pytest ...", prompt(ticket, {"branch": "kanbot/1"}, project, "x"))
        self.assertIn("    uv run pytest ...", review_prompt(ticket, "main", "kanbot/1", project))
        self.assertIn("Bash(uv run pytest:*)", review_command("claude", "p", "s", project))
        self.assertNotIn("Read", review_command("claude", "p", "s", project)[-1:])
        bare = prompt(ticket, {"branch": "kanbot/1"}, {**project, "allowed_tools": ""}, "x")
        self.assertIn("can't run the project's tests", bare)


class OrderTest(RunnerBase):
    def test_runs_wait_for_their_dependencies(self):
        first = self.ticket("first")
        second = self.call(
            "POST", "/api/tickets", {"title": "second", "project": "atlas", "depends_on": [first]}
        )[1]["id"]
        later = self.queue(second)
        self.runner.tick()
        self.assertEqual(self.get_run(later)["status"], "queued")
        self.call("PATCH", f"/api/tickets/{first}", {"status": "done"})
        self.runner.tick()
        self.assertEqual(self.get_run(later)["status"], "running")
        self.wait_for_exit()

    def test_worktrees_borrow_installed_packages(self):
        (self.repo / "node_modules" / "tool").mkdir(parents=True)
        run_id = self.queue(self.ticket())
        self.runner.tick()
        self.wait_for_exit()
        linked = Path(self.get_run(run_id)["worktree"]) / "node_modules"
        self.assertTrue(linked.is_symlink())
        self.assertTrue((linked / "tool").is_dir())
        status = subprocess.run(
            ["git", "-C", str(linked.parent), "status", "--porcelain"],
            capture_output=True,
            text=True,
        ).stdout
        self.assertNotIn("node_modules", status)


class BaseMovedOnTest(RunnerBase):
    """A rerun merges the base branch into the reused branch first."""

    def setUp(self):
        super().setUp()
        for key in ("GIT_AUTHOR", "GIT_COMMITTER"):
            for part, value in (("NAME", "t"), ("EMAIL", "t@example.com")):
                os.environ[f"{key}_{part}"] = value
                self.addCleanup(os.environ.pop, f"{key}_{part}", None)

    def commit_on_main(self, name, text):
        (self.repo / name).write_text(text)
        subprocess.run(["git", "-C", str(self.repo), "add", name], check=True)
        subprocess.run(
            ["git", "-C", str(self.repo), "commit", "-q", "-m", f"Main: {name}"], check=True
        )

    def first_run(self):
        ticket_id = self.ticket()
        self.queue(ticket_id)
        self.runner.tick()
        self.wait_for_exit()
        self.runner.tick()  # Finished; the review is queued.
        self.wait_for_exit()
        self.runner.tick()
        [review] = self.call("GET", f"/api/reviews?ticket={ticket_id}")[1]
        return ticket_id, review

    def rerun(self, review):
        self.call("POST", f"/api/reviews/{review['id']}/decision", {"action": "send_back"})
        self.runner.tick()
        self.wait_for_exit()
        [run] = self.call("GET", f"/api/runs?ticket={review['ticket_id']}")[1][:1]
        return run

    def prompt_of(self, run):
        first = Path(run["log_path"]).read_text().splitlines()[0]
        return json.loads(first)["prompt"]

    def test_clean_merge_before_the_run(self):
        ticket_id, review = self.first_run()
        self.commit_on_main("other.txt", "from main\n")
        run = self.rerun(review)
        worktree = Path(run["worktree"])
        self.assertTrue((worktree / "other.txt").exists(), "main was merged in")
        log = subprocess.run(
            ["git", "-C", str(worktree), "log", "--format=%s", "-3"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()
        self.assertEqual(log[0], "Do the work")
        self.assertIn("Merge branch 'main'", log[1])
        notes = [n["body"] for n in self.call("GET", f"/api/tickets/{ticket_id}")[1]["notes"]]
        self.assertIn(f"Merged main into kanbot/{ticket_id} before the run.", notes)
        self.assertNotIn("conflicts in these files", self.prompt_of(run))

    def test_conflict_is_left_for_the_agent(self):
        ticket_id, review = self.first_run_committing()
        self.commit_on_main("work.txt", "main's version\n")
        run = self.rerun(review)
        worktree = Path(run["worktree"])
        merging = subprocess.run(
            ["git", "-C", str(worktree), "rev-parse", "-q", "--verify", "MERGE_HEAD"],
            capture_output=True,
        )
        self.assertEqual(merging.returncode, 0, "the merge is left in progress")
        text = self.prompt_of(run)
        self.assertIn("main has moved on", text)
        self.assertIn("    work.txt", text)
        self.assertIn("git commit --no-edit", text)
        notes = [n["body"] for n in self.call("GET", f"/api/tickets/{ticket_id}")[1]["notes"]]
        self.assertTrue(any("conflicts (work.txt)" in n for n in notes), notes)

    def first_run_committing(self):
        result = self.first_run()
        # The next agent only reads its prompt and exits, leaving the merge as it was.
        os.environ["FAKE_MODE"] = "error"
        return result
