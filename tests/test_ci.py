import json
import stat
import subprocess
import sys

from test_runner import RunnerBase

from kanbot.ci import CiWatch

# Stands in for gh: lists the runs in runs.json beside it, and prints a log.
FAKE_GH = f"""#!{sys.executable}
import pathlib, sys
here = pathlib.Path(__file__).parent
if (here / "refuse").exists():
    sys.exit("HTTP 403: Resource not accessible")
if sys.argv[1:3] == ["run", "list"]:
    print((here / "runs.json").read_text())
else:
    print("test\\tstep\\t2026-01-01T00:00:00.1Z AssertionError: 'started' != 'stopped'")
    print("test\\tstep\\t2026-01-01T00:00:00.2Z ##[error]Process completed with exit code 1.")
    print("test\\tstep\\t2026-01-01T00:00:00.3Z Cleaning up orphan processes")
"""


class CiWatchTest(RunnerBase):
    def setUp(self):
        super().setUp()
        (self.repo / ".github" / "workflows").mkdir(parents=True)
        git = ["git", "-C", str(self.repo), "remote", "add", "origin"]
        subprocess.run([*git, "git@github.com:me/atlas.git"], check=True)
        gh = self.tmp / "gh"
        gh.write_text(FAKE_GH)
        gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
        self.watch = CiWatch(self.runner.board, str(gh))

    def check(self, *results):
        runs = [
            {
                "databaseId": number,
                "workflowName": "CI",
                "status": "completed",
                "conclusion": conclusion,
                "url": f"https://github.com/me/atlas/actions/runs/{number}",
                "displayTitle": "Change something",
            }
            for number, conclusion in results
        ]
        (self.tmp / "runs.json").write_text(json.dumps(runs))
        return self.watch.check(self.runner.projects())

    def tickets(self):
        return self.call("GET", "/api/tickets?project=atlas")[1]

    def test_a_failing_workflow_gets_one_ticket_until_it_passes(self):
        self.assertEqual(self.check((1, "success"))[0], 0)
        self.assertEqual(self.check((2, "failure"), (1, "success"))[0], 1)
        [ticket] = self.tickets()
        self.assertEqual((ticket["title"], ticket["priority"]), ("CI is failing: CI", "high"))
        self.assertIn("actions/runs/2", ticket["description"])
        notes = self.call("GET", f"/api/tickets/{ticket['id']}")[1]["notes"]
        self.assertIn("\nAssertionError", notes[0]["body"])
        self.assertNotIn("Cleaning up", notes[0]["body"])
        kinds = [i["kind"] for i in self.call("GET", "/api/inbox")[1]["items"]]
        self.assertEqual(kinds, ["ci"])

        # Still failing, or running again: nothing new.
        self.assertEqual(self.check((3, "failure"), (2, "failure"))[0], 0)
        self.assertEqual(self.check((4, "success"), (3, "failure"))[0], 1)
        self.assertEqual(self.tickets()[0]["status"], "cancelled")
        # A later failure is a new ticket; the old run never is again.
        self.assertEqual(self.check((2, "failure"))[0], 0)
        self.assertEqual(self.check((5, "failure"))[0], 1)

    def test_a_refused_project_is_reported_and_one_without_ci_is_skipped(self):
        (self.tmp / "refuse").touch()
        with self.assertRaisesRegex(RuntimeError, "Couldn't read atlas .*403"):
            self.check((1, "failure"))
        (self.repo / ".github" / "workflows").rmdir()
        self.assertEqual(self.check((1, "failure")), (0, "Nothing new in 0 projects."))
