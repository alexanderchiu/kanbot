import os
import unittest

from test_runner import RunnerBase

from kanbot.checkins import stamp_before
from kanbot.jobs import HISTORY_KEPT, HISTORY_SHOWN


class SchedulerBase(RunnerBase):
    def setUp(self):
        super().setUp()
        os.environ["FAKE_MODE"] = "hang"
        self.addCleanup(os.environ.pop, "FAKE_MODE", None)

    def job(self, name):
        return next(j for j in self.call("GET", "/api/jobs")[1] if j["name"] == name)

    def run_now(self, name):
        status, job = self.call("PATCH", f"/api/jobs/{name}", {"run_now": True})
        self.assertEqual(status, 200, job)
        self.assertTrue(job["due"])
        return self.runner.scheduler.run_due()

    def quiet(self, ticket_id, minutes):
        self.sql(
            "UPDATE tickets SET updated_at = :stamp WHERE id = :id",
            {"stamp": stamp_before(minutes), "id": ticket_id},
        )

    def notes(self, ticket_id):
        return [n["body"] for n in self.call("GET", f"/api/tickets/{ticket_id}")[1]["notes"]]

    def get_ticket(self, ticket_id):
        return self.call("GET", f"/api/tickets/{ticket_id}")[1]


class JobsApiTest(SchedulerBase):
    def test_board_creates_the_jobs_not_yet_due(self):
        jobs = self.call("GET", "/api/jobs")[1]
        self.assertEqual([j["name"] for j in jobs], ["checkins", "audit", "ci", "pickup"])
        for job in jobs:
            self.assertTrue(job["enabled"])
            self.assertFalse(job["due"])
            self.assertIsNotNone(job["next_run_at"])
            self.assertTrue(job["description"])
        self.assertEqual(jobs[0]["interval_minutes"], 60)
        # A runner pass with nothing due runs nothing.
        self.assertEqual(self.runner.scheduler.run_due(), [])

    def test_settings_and_validation(self):
        job = self.call("PATCH", "/api/jobs/audit", {"interval_minutes": 15, "enabled": False})[1]
        self.assertEqual((job["interval_minutes"], job["enabled"]), (15, False))
        for body in (
            {"interval_minutes": 0},
            {"interval_minutes": "5"},
            {"enabled": "yes"},
            {"when": "now"},
        ):
            self.assertEqual(self.call("PATCH", "/api/jobs/audit", body)[0], 400, body)
        self.assertEqual(self.call("PATCH", "/api/jobs/nope", {"enabled": True})[0], 404)
        bad = {"status": "fine"}
        self.assertEqual(self.call("POST", "/api/jobs/audit/runs", bad)[0], 400)

    def test_disabled_jobs_wait_but_run_now_still_runs_them(self):
        self.call("PATCH", "/api/jobs/pickup", {"enabled": False})
        self.sql("UPDATE jobs SET next_run_at = '2000-01-01T00:00:00Z'")
        self.assertNotIn("pickup", self.runner.scheduler.run_due())
        self.assertEqual(self.run_now("pickup"), ["pickup"])
        job = self.job("pickup")
        self.assertFalse(job["run_requested"])
        self.assertEqual(job["last_status"], "ok")
        self.assertEqual(job["last_message"], "No project has auto pickup on.")
        self.assertGreater(job["next_run_at"], job["last_run_at"])

    def test_history_is_short(self):
        for i in range(HISTORY_KEPT + 3):
            self.call("POST", "/api/jobs/audit/runs", {"status": "ok", "message": str(i)})
        job = self.job("audit")
        self.assertEqual(len(job["history"]), HISTORY_SHOWN)
        self.assertEqual(job["history"][0]["message"], str(HISTORY_KEPT + 2))
        kept = self.sql("SELECT COUNT(*) FROM job_runs WHERE job = 'audit'")[0][0]
        self.assertEqual(kept, HISTORY_KEPT)

    def test_job_errors_are_recorded(self):
        self.sql(
            "INSERT INTO jobs (name, interval_minutes, run_requested, created_at,"
            " updated_at) VALUES ('mystery', 5, 1, 'x', 'x')"
        )
        self.assertIn("mystery", self.runner.scheduler.run_due())
        job = self.job("mystery")
        self.assertEqual(job["last_status"], "error")
        self.assertIn("doesn't know", job["last_message"])

    def test_checkin_job_asks_about_quiet_tickets(self):
        ticket = self.ticket()
        self.call("PATCH", f"/api/tickets/{ticket}", {"status": "blocked", "assignee": "ana"})
        self.quiet(ticket, 61)
        self.run_now("checkins")
        self.assertIn("still blocked", self.notes(ticket)[-1])
        self.assertEqual(self.job("checkins")["last_message"], f"Asked about #{ticket}.")


class CheckinMinutesTest(unittest.TestCase):
    def test_checkin_minutes_is_the_first_interval(self):
        import tempfile
        from pathlib import Path

        from kanbot.web import make_server

        with tempfile.TemporaryDirectory() as tmp:
            for minutes, expected in ((15, (15, True)), (0, (60, False))):
                server = make_server(str(Path(tmp) / f"{minutes}.db"), 0, checkin_minutes=minutes)
                try:
                    with server.db.connect() as conn:
                        row = conn.execute(
                            "SELECT interval_minutes, enabled FROM jobs WHERE name = 'checkins'"
                        ).one()
                finally:
                    server.server_close()
                self.assertEqual((row["interval_minutes"], bool(row["enabled"])), expected)


class AuditTest(SchedulerBase):
    def test_returns_runner_tickets_without_a_run(self):
        orphan = self.ticket("orphan")
        self.call(
            "PATCH",
            f"/api/tickets/{orphan}",
            {"status": "in_progress", "assignee": "kanbot-runner"},
        )
        self.quiet(orphan, 10)
        running = self.ticket("running")
        self.queue(running)
        self.runner.tick()  # Starts it, so it's in progress with a run going.
        self.quiet(running, 10)
        fresh = self.ticket("fresh")
        self.call(
            "PATCH", f"/api/tickets/{fresh}", {"status": "in_progress", "assignee": "kanbot-runner"}
        )
        blocked = self.ticket("blocked")
        self.call(
            "PATCH", f"/api/tickets/{blocked}", {"status": "blocked", "assignee": "kanbot-runner"}
        )
        self.quiet(blocked, 10)
        done = self.ticket("done")
        self.call("PATCH", f"/api/tickets/{done}", {"status": "done", "assignee": "kanbot-runner"})

        self.run_now("audit")
        ticket = self.get_ticket(orphan)
        self.assertEqual((ticket["status"], ticket["assignee"]), ("follow_up", None))
        self.assertIn("Audit: no agent run", ticket["notes"][-1]["body"])
        self.assertEqual(self.get_ticket(running)["status"], "in_progress")
        self.assertEqual(self.get_ticket(fresh)["status"], "in_progress", "too recent to judge")
        # A blocked ticket is waiting on the user, on purpose.
        self.assertEqual(self.get_ticket(blocked)["status"], "blocked")
        self.assertEqual(self.get_ticket(done)["notes"], [])
        self.assertEqual(self.job("audit")["last_message"], f"Returned #{orphan} to Follow-up.")

    def session(self, session_id, ticket_id, end=True):
        def event(name, **fields):
            body = {"session_id": session_id, "hook_event_name": name, "cwd": "/w", **fields}
            self.call("POST", "/api/agent-events", body)

        claim = f"curl -s {self.base}/api/tickets/{ticket_id}/claim -d x"
        event("PreToolUse", tool_name="Bash", tool_input={"command": claim})
        if end:
            event("SessionEnd")

    def test_flags_work_whose_session_ended_once(self):
        ended = self.ticket("ended")
        self.call("PATCH", f"/api/tickets/{ended}", {"status": "in_progress", "assignee": "ana"})
        self.session("s-ended", ended)
        live = self.ticket("live")
        self.call("PATCH", f"/api/tickets/{live}", {"status": "in_progress", "assignee": "bo"})
        self.session("s-live", live, end=False)
        recent = self.ticket("recent")
        self.call("PATCH", f"/api/tickets/{recent}", {"status": "in_progress", "assignee": "cy"})
        self.session("s-recent", recent)
        nobody = self.ticket("no session")
        self.call("PATCH", f"/api/tickets/{nobody}", {"status": "in_progress", "assignee": "di"})
        for ticket in (ended, live, nobody):
            self.quiet(ticket, 45)

        self.run_now("audit")
        [flag] = self.notes(ended)
        self.assertTrue(flag.startswith("Audit: @ana, the agent session on this ticket ended"))
        self.assertEqual(self.get_ticket(ended)["status"], "in_progress", "only flagged")
        self.assertEqual(self.notes(live), [])
        self.assertEqual(self.notes(recent), [])
        self.assertEqual(self.notes(nobody), [])
        # Quiet again, but nothing new from the session: no second note.
        self.quiet(ended, 45)
        self.run_now("audit")
        self.assertEqual(len(self.notes(ended)), 1)
        self.assertEqual(self.job("audit")["last_message"], "Nothing to fix.")


class PickupTest(SchedulerBase):
    def test_only_opted_in_projects_within_limits(self):
        self.call("PUT", "/api/projects/atlas", {"max_agents": 2})
        first, second, third = (self.ticket(t) for t in ("one", "two", "three"))
        self.run_now("pickup")
        self.assertEqual(self.call("GET", "/api/runs")[1], [], "auto pickup is off by default")

        status, project = self.call("PUT", "/api/projects/atlas", {"auto_pickup": True})
        self.assertEqual((status, project["auto_pickup"]), (200, True))
        self.assertEqual(self.call("PUT", "/api/projects/atlas", {"auto_pickup": 1})[0], 400)
        self.run_now("pickup")
        runs = self.call("GET", "/api/runs")[1]
        # Two agents at once in the project, so only two are queued.
        self.assertEqual(sorted(r["ticket_id"] for r in runs), [first, second])
        self.assertIn("automatically", self.notes(first)[-1])
        message = self.job("pickup")["last_message"]
        self.assertEqual(message, f"Queued runs for #{first}, #{second}.")
        self.run_now("pickup")
        self.assertEqual(len(self.call("GET", "/api/runs")[1]), 2)
        self.assertEqual(self.notes(third), [])
        self.runner.tick()
        self.wait_for_exit_of_hangs()

    def wait_for_exit_of_hangs(self):
        for child in self.runner.children.values():
            child.kill()
            child.wait()

    def test_skips_ideas_others_work_blocked_and_runner_limit(self):
        self.call("PUT", "/api/projects/atlas", {"auto_pickup": True, "max_agents": 5})
        idea = self.call(
            "POST", "/api/tickets", {"title": "idea", "project": "atlas", "idea": True}
        )[1]["id"]
        theirs = self.ticket("theirs")
        self.call("PATCH", f"/api/tickets/{theirs}", {"assignee": "ana"})
        first = self.ticket("first")
        waits = self.call(
            "POST", "/api/tickets", {"title": "waits", "project": "atlas", "depends_on": [first]}
        )[1]["id"]
        mine = self.ticket("mine")
        self.call("PATCH", f"/api/tickets/{mine}", {"assignee": "kanbot-runner"})
        extra = self.ticket("extra")
        self.run_now("pickup")
        queued = sorted(r["ticket_id"] for r in self.call("GET", "/api/runs")[1])
        # The runner runs two agents at once.
        self.assertEqual(queued, [first, mine])
        for skipped in (idea, theirs, waits, extra):
            self.assertNotIn(skipped, queued)
        self.run_now("pickup")
        self.assertEqual(
            self.job("pickup")["last_message"],
            "No room: the runner's agents are all busy or queued.",
        )


class ActivityTest(SchedulerBase):
    def test_heartbeat_runs_waiting_reasons_and_feed(self):
        status, activity = self.call("GET", "/api/activity")
        self.assertEqual(status, 200)
        self.assertFalse(activity["runner"]["alive"])
        self.assertEqual(activity["runs"], [])

        first = self.ticket("first")
        waits = self.call(
            "POST", "/api/tickets", {"title": "waits", "project": "atlas", "depends_on": [first]}
        )[1]["id"]
        runs = [self.queue(first), self.queue(waits), self.queue(self.ticket("third"))]
        self.assertEqual(
            self.call("GET", "/api/activity")[1]["runs"][0]["waiting"], "runner not running"
        )
        self.runner.tick()
        activity = self.call("GET", "/api/activity")[1]
        self.assertTrue(activity["runner"]["alive"])
        self.assertEqual(activity["runner"]["max_agents"], 2)
        by_id = {r["id"]: r for r in activity["runs"]}
        self.assertEqual(by_id[runs[0]]["status"], "running")
        self.assertIsNone(by_id[runs[0]]["waiting"])
        self.assertEqual(by_id[runs[0]]["branch"], f"kanbot/{first}")
        self.assertEqual(by_id[runs[1]]["waiting"], f"waits for #{first}")
        self.assertEqual(by_id[runs[2]]["waiting"], "project limit (1 at once)")
        self.call("PUT", "/api/projects/atlas", {"max_agents": 5})
        self.runner.max_agents = 1
        self.runner.heartbeat()
        activity = self.call("GET", "/api/activity")[1]
        self.assertEqual(activity["runs"][2]["waiting"], "runner limit (1 at once)")
        self.sql("UPDATE heartbeats SET seen_at = :old", {"old": stamp_before(1)})
        self.assertFalse(self.call("GET", "/api/activity")[1]["runner"]["alive"])

        events = [(e["event"], e.get("ticket_id")) for e in activity["feed"]]
        self.assertIn(("started", first), events)
        self.assertIn(("queued", waits), events)
        self.call("PATCH", f"/api/runs/{runs[0]}", {"status": "stopping"})
        self.runner.tick()
        self.wait_for_exit()
        self.runner.tick()
        feed = self.call("GET", "/api/activity")[1]["feed"]
        # Not necessarily first: the same pass starts the next run, maybe a second later.
        stopped = next(e for e in feed if e["event"] == "stopped")
        self.assertIn("Run 1 stopped", stopped["text"])
        self.assertEqual(stopped["ticket_title"], "first")
        # Job runs that did nothing stay out of the feed; ones that acted show.
        self.call("POST", "/api/jobs/audit/runs", {"status": "ok", "message": "Nothing."})
        self.call("POST", "/api/jobs/audit/runs", {"status": "ok", "message": "Did", "count": 1})
        feed = self.call("GET", "/api/activity")[1]["feed"]
        jobs = [e["text"] for e in feed if e["kind"] == "job"]
        self.assertEqual(jobs, ["Job audit: Did"])
        self.assertEqual(len(self.call("GET", "/api/activity")[1]["jobs"]), 4)

    def test_heartbeat_is_checked(self):
        self.assertEqual(self.call("POST", "/api/runner/heartbeat", {"pid": "x"})[0], 400)
        self.assertEqual(self.call("POST", "/api/runner/heartbeat", {"cpu": 1})[0], 400)


if __name__ == "__main__":
    unittest.main()
