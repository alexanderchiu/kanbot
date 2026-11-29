import io
import subprocess
import sys
import unittest
import unittest.mock
from shutil import which


class CliTest(unittest.TestCase):
    def check_help(self, command):
        result = subprocess.run(command, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--checkin-minutes", result.stdout)

    def test_module_help(self):
        self.check_help([sys.executable, "-m", "kanbot", "--help"])

    def test_script_help(self):
        script = which("kanbot")
        if script is None:
            self.skipTest("kanbot script isn't on PATH; run with uv run pytest")
        self.check_help([script, "--help"])


class WatchTest(unittest.TestCase):
    def setUp(self):
        from kanbot.watch import watch

        self.watch = watch
        self.pages = []
        self.asked = []
        patcher = unittest.mock.patch("kanbot.watch.fetch", self.fetch)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fetch(self, url, path):
        self.asked.append(path)
        return self.pages.pop(0)

    def page(self, entries, offset, status="running", resume=None):
        active = status in ("queued", "running", "stopping")
        return {
            "entries": entries,
            "offset": offset,
            "skipped": 0,
            "status": status,
            "active": active,
            "resume": resume,
        }

    def test_follows_until_the_run_ends_then_says_how_to_resume(self):
        long = "\n".join(f"line {i}" for i in range(10))
        self.pages = [
            self.page([{"kind": "tool", "text": "Bash: ls"}, {"kind": "output", "text": long}], 50),
            self.page([], 50),
            self.page(
                [{"kind": "done", "text": "Session finished: ok"}],
                90,
                "finished",
                "cd /w && claude --resume s",
            ),
        ]
        out = io.StringIO()
        self.watch("http://board", 7, out=out, sleep=lambda _: None)
        self.assertEqual(
            self.asked,
            [
                "/api/runs/7/transcript?after=0",
                "/api/runs/7/transcript?after=50",
                "/api/runs/7/transcript?after=50",
            ],
        )
        text = out.getvalue()
        self.assertIn("Tool    Bash: ls", text)
        self.assertIn("        line 3\n        … 6 more lines", text)
        self.assertNotIn("line 4", text)
        self.assertIn("Session finished: ok", text)
        self.assertIn(
            "Run 7 is finished.\nTo continue it, run:\n  cd /w && claude --resume s", text
        )

    def test_no_follow_reads_once(self):
        self.pages = [self.page([{"kind": "text", "text": "Hi"}], 10, resume="cd /w && x")]
        out = io.StringIO()
        self.watch("http://board", 7, follow=False, out=out)
        self.assertIn("Claude  Hi", out.getvalue())
        self.assertIn("To take over, stop the run, then run:", out.getvalue())
