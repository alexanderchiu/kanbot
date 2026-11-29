import json
import tempfile
import unittest
from pathlib import Path

from kanbot.transcript import ENTRY_LIMIT, read_transcript

EVENTS = [
    {"type": "system", "subtype": "init", "cwd": "/work", "model": "claude-x"},
    {"type": "system", "subtype": "thinking_tokens", "estimated_tokens": 5},
    {"type": "rate_limit_event"},
    {
        "type": "assistant",
        "message": {
            "content": [
                {"type": "thinking", "thinking": "secret"},
                {"type": "text", "text": "Reading the code."},
                {"type": "tool_use", "name": "Bash", "input": {"command": "ls src"}},
                {"type": "tool_use", "name": "TodoWrite", "input": {"todos": []}},
            ]
        },
    },
    {
        "type": "user",
        "message": {
            "content": [
                {"type": "tool_result", "content": "a.py\nb.py"},
                {
                    "type": "tool_result",
                    "content": [{"type": "text", "text": "nope"}],
                    "is_error": True,
                },
            ]
        },
    },
    {"type": "system", "subtype": "permission_denied", "tool_name": "Bash"},
    {"type": "result", "subtype": "success", "is_error": False, "result": "Did it."},
]


def write_log(path, events, tail=b""):
    path.write_bytes(b"".join(json.dumps(e).encode() + b"\n" for e in events) + tail)


class TranscriptTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.log = Path(self.dir.name) / "run.log"

    def test_events_become_readable_entries(self):
        write_log(self.log, EVENTS)
        entries = read_transcript(self.log)["entries"]
        self.assertEqual(
            [(e["kind"], e["text"]) for e in entries],
            [
                ("start", "Session started in /work (claude-x)"),
                ("text", "Reading the code."),
                ("tool", "Bash: ls src"),
                ("tool", "TodoWrite"),
                ("output", "a.py\nb.py"),
                ("error", "nope"),
                ("denied", "Refused Bash"),
                ("done", "Session finished: Did it."),
            ],
        )

    def test_reads_follow_on_from_the_offset_and_wait_for_whole_lines(self):
        write_log(self.log, EVENTS[:1], tail=b'{"type": "result", "res')
        first = read_transcript(self.log)
        self.assertEqual(len(first["entries"]), 1)
        write_log(self.log, EVENTS)
        second = read_transcript(self.log, first["offset"])
        self.assertEqual(second["entries"][0]["text"], "Reading the code.")
        self.assertEqual(second["entries"][-1]["kind"], "done")
        self.assertEqual(read_transcript(self.log, second["offset"])["entries"], [])

    def test_long_sessions_keep_the_newest_entries(self):
        say = [
            {"type": "assistant", "message": {"content": f"line {i}"}}
            for i in range(ENTRY_LIMIT + 5)
        ]
        write_log(self.log, say)
        read = read_transcript(self.log)
        self.assertEqual(read["skipped"], 5)
        self.assertEqual(read["entries"][-1]["text"], f"line {ENTRY_LIMIT + 4}")

    def test_missing_log_and_junk_lines(self):
        self.assertEqual(read_transcript(None)["entries"], [])
        self.log.write_bytes(b"not json\n[1]\n")
        self.assertEqual(read_transcript(self.log)["entries"], [])
