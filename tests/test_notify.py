from test_runner import RunnerBase

from kanbot.notify import Notifier, announcements


def item(key, kind="question"):
    return {
        "key": key,
        "kind": kind,
        "ticket_id": 1,
        "title": "Ship it",
        "text": "Where to?\nMore.",
    }


class AnnouncementsTest(RunnerBase):
    def test_new_items_once_and_many_as_a_summary(self):
        [(title, body)] = announcements([item("a")], set(), "http://board")
        self.assertEqual(title, "Question: #1 Ship it")
        self.assertEqual(body, "Where to?\nhttp://board/#inbox")
        self.assertEqual(announcements([item("a")], {"a"}, "u"), [])
        many = [item(str(n)) for n in range(5)]
        self.assertEqual(announcements(many, set(), "u"), [("5 waiting on you", "u/#inbox")])
        # On first start, one summary rather than one for everything already there.
        self.assertEqual(announcements([item("a")], None, "u"), [("1 waiting on you", "u/#inbox")])
        [(title, body)] = announcements([item("a", "stale"), item("b", "stale")], set(), "u")
        self.assertEqual(
            (title, body.split("\n")[0]),
            ("Do we really need these?", "2 old tickets in Follow-up."),
        )

    def test_the_runner_remembers_what_it_announced(self):
        sent = []
        notifier = Notifier(self.runner.board, self.tmp / "data", lambda *a: sent.append(a))
        notifier.run()
        self.assertEqual(sent, [])
        ticket_id = self.ticket()
        self.call("PATCH", f"/api/tickets/{ticket_id}", {"status": "blocked"})
        notifier.run()
        notifier.run()
        self.assertEqual(len(sent), 1)
        # Answered and blocked again: announced again.
        self.call("PATCH", f"/api/tickets/{ticket_id}", {"status": "follow_up"})
        notifier.run()
        self.call("PATCH", f"/api/tickets/{ticket_id}", {"status": "blocked"})
        notifier.run()
        self.assertEqual(len(sent), 2)
