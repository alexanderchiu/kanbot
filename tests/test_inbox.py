import os
from pathlib import Path

from test_runner import RunnerBase

from kanbot.checkins import stamp_before


class InboxTest(RunnerBase):
    def items(self, kind=None):
        items = self.call("GET", "/api/inbox")[1]["items"]
        return [i for i in items if kind in (None, i["kind"])]

    def block(self, ticket_id, question="Which database?"):
        self.call("PATCH", f"/api/tickets/{ticket_id}", {"status": "blocked"})
        self.note(ticket_id, f"Blocked: {question}", "kanbot-runner")

    def note(self, ticket_id, body, author):
        self.call("POST", f"/api/tickets/{ticket_id}/notes", {"body": body, "author": author})

    def get_ticket(self, ticket_id):
        return self.call("GET", f"/api/tickets/{ticket_id}")[1]

    def test_blocked_tickets_show_what_they_ask(self):
        ticket_id = self.ticket()
        self.block(ticket_id)
        # Reports and check-ins aren't the question.
        self.note(ticket_id, "Run 1 finished: no commits.", "kanbot-runner")
        self.note(ticket_id, "@ana is this still blocked?", "kanbot")
        waiting = self.ticket("waits")
        self.call("PATCH", f"/api/tickets/{waiting}", {"depends_on": [ticket_id]})
        self.call("PATCH", f"/api/tickets/{waiting}", {"status": "blocked"})

        [item] = self.items("question")
        self.assertEqual(item["ticket_id"], ticket_id)
        self.assertEqual(item["text"], "Blocked: Which database?")
        self.assertTrue(item["can_run"])

    def test_answering_returns_the_ticket_and_resumes_the_session(self):
        ticket_id = self.ticket()
        first = self.queue(ticket_id)
        self.runner.tick()
        self.block(ticket_id)
        self.wait_for_exit()
        self.runner.tick()
        session = self.get_run(first)["session_id"]

        status, reply = self.call(
            "POST", f"/api/tickets/{ticket_id}/answer", {"answer": "SQLite", "run": True}
        )
        self.assertEqual(status, 200, reply)
        self.assertEqual(reply["ticket"]["status"], "follow_up")
        self.assertEqual(reply["ticket"]["notes"][-1]["body"], "Answer: SQLite")
        self.assertEqual(reply["run"]["resume_session"], session)
        self.assertEqual(self.items("question"), [])

        self.runner.tick()
        run = self.get_run(reply["run"]["id"])
        self.assertEqual(run["session_id"], session)
        self.wait_for_exit()
        log = Path(run["log_path"]).read_text()
        self.assertIn("the user has answered", log)
        self.assertIn("Answer: SQLite", log)

    def test_answer_alone_queues_nothing_and_bad_answers_change_nothing(self):
        ticket_id = self.ticket()
        path = f"/api/tickets/{ticket_id}/answer"
        self.assertEqual(self.call("POST", path, {"answer": "yes"})[0], 409)
        self.block(ticket_id)
        self.assertEqual(self.call("POST", path, {"answer": " "})[0], 400)
        status, reply = self.call("POST", path, {"answer": "yes"})
        self.assertEqual((status, reply["run"]), (200, None))

        # A run that can't be queued leaves the ticket blocked, with no note.
        unlinked = self.ticket("elsewhere", project="nowhere")
        self.block(unlinked)
        status, _ = self.call(
            "POST", f"/api/tickets/{unlinked}/answer", {"answer": "yes", "run": True}
        )
        self.assertEqual(status, 409)
        ticket = self.get_ticket(unlinked)
        self.assertEqual((ticket["status"], len(ticket["notes"])), ("blocked", 1))

    def test_web_access_is_asked_for_and_only_an_answer_grants_it(self):
        os.environ["FAKE_MODE"] = "hang"
        self.addCleanup(os.environ.pop, "FAKE_MODE", None)
        ticket_id = self.ticket()
        first = self.queue(ticket_id)
        self.runner.tick()
        self.assertIn("Needs web access:", self.command_of(first))
        self.assertNotIn("WebSearch", " ".join(self.command_of(first).split("--allowedTools")[1:]))
        self.call("PATCH", f"/api/tickets/{ticket_id}", {"status": "blocked"})
        self.note(ticket_id, "Needs web access: compare two libraries", "kanbot-runner")
        self.kill_children()
        self.runner.tick()
        self.assertTrue(self.items("question")[0]["wants_web"])
        self.assertFalse(self.get_ticket(ticket_id)["web_access"])
        self.assertEqual(
            self.call("PATCH", f"/api/tickets/{ticket_id}", {"web_access": True})[0], 400
        )

        status, reply = self.call(
            "POST", f"/api/tickets/{ticket_id}/answer", {"web": True, "run": True}
        )
        self.assertEqual(status, 200, reply)
        self.assertTrue(reply["ticket"]["web_access"])
        self.assertIn("Web access allowed", reply["ticket"]["notes"][-1]["body"])
        self.runner.tick()
        self.assertIn("WebSearch", self.command_of(reply["run"]["id"]))
        self.assertIn("let you use the web", self.command_of(reply["run"]["id"]))

    def command_of(self, run_id):
        """The command line of a running (fake) agent."""
        pid = self.get_run(run_id)["pid"]
        return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode()

    def test_a_ticket_with_no_project_asks_which_one(self):
        ticket_id = self.ticket("somewhere", project=None)
        self.call("POST", "/api/tickets", {"title": "just an idea", "idea": True})
        [item] = self.items("unclear")
        self.assertEqual((item["ticket_id"], item["can_run"]), (ticket_id, False))
        self.call("PATCH", f"/api/tickets/{ticket_id}", {"project": "atlas"})
        self.assertEqual(self.items("unclear"), [])

    def test_old_follow_up_tickets_ask_whether_theyre_needed(self):
        old, fresh = self.ticket("old"), self.ticket("fresh")
        self.sql(
            "UPDATE tickets SET updated_at = :stamp WHERE id = :id",
            {"stamp": stamp_before(15 * 24 * 60), "id": old},
        )
        [item] = self.items("stale")
        self.assertEqual((item["ticket_id"], item["text"]), (old, "Do we really need this?"))
        self.assertNotEqual(item["ticket_id"], fresh)
        os.environ["KANBOT_STALE_DAYS"] = "0"
        self.addCleanup(os.environ.pop, "KANBOT_STALE_DAYS", None)
        self.assertEqual(self.items("stale"), [])
        os.environ["KANBOT_STALE_DAYS"] = "14"
        # A note keeps it for another round.
        self.note(old, "Still wanted.", "user")
        self.assertEqual(self.items("stale"), [])

    def test_failed_runs_and_undecided_reviews_wait_for_you(self):
        os.environ["FAKE_MODE"] = "error"
        failed = self.ticket("fails")
        self.queue(failed)
        self.runner.tick()
        self.wait_for_exit()
        self.runner.tick()
        os.environ["FAKE_MODE"] = "commit"
        reviewed = self.ticket("works")
        self.queue(reviewed)
        for _ in range(4):
            self.runner.tick()
            self.wait_for_exit()
        self.assertEqual([i["ticket_id"] for i in self.items("failed")], [failed])
        self.assertEqual([i["ticket_id"] for i in self.items("review")], [reviewed])
