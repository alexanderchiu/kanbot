import json
import sqlite3
import tempfile
import threading
import unittest
import urllib.request
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from backends import SqliteBackend

from kanbot.cli import main
from kanbot.db import Database
from kanbot.schema import metadata
from kanbot.web import make_server


def call(base, method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(base + path, data=data, method=method)
    with urllib.request.urlopen(request) as response:
        return json.load(response)


class Serving:
    """Run a server on a database for the length of a with block."""

    def __init__(self, database):
        self.server = make_server(database, 0)

    def __enter__(self):
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{self.server.server_port}"

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()


class MigrationsTest(SqliteBackend, unittest.TestCase):
    def setUp(self):
        self.db = self.new_database()
        self.database = Database(self.db)
        self.addCleanup(self.database.close)

    def test_new_database_is_at_head_and_matches_schema(self):
        self.assertEqual(self.database.revisions(), (None, "0001"))
        self.database.upgrade()
        self.assertEqual(self.database.revisions(), ("0001", "0001"))
        self.assertFalse(self.database.needs_upgrade())
        with self.database.engine.connect() as conn:
            diff = compare_metadata(MigrationContext.configure(conn), metadata)
        self.assertEqual(diff, [], "the migrations and kanbot/schema.py disagree")

    def test_upgrade_is_safe_to_repeat_and_downgrade_removes_everything(self):
        self.database.upgrade()
        self.database.upgrade()
        with self.database.transaction() as conn:
            command.downgrade(self.database.alembic_config(conn.connection), "base")
        tables = sa.inspect(self.database.engine).get_table_names()
        self.assertEqual(set(tables) & set(metadata.tables), set())

    def test_concurrent_upgrades_take_turns(self):
        errors = []

        def upgrade():
            database = Database(self.db)
            try:
                database.upgrade()
            except Exception as error:
                errors.append(error)
            finally:
                database.close()

        threads = [threading.Thread(target=upgrade) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(self.database.revisions()[0], "0001")


class LegacyFileTest(unittest.TestCase):
    def test_unversioned_file_is_upgraded_and_stamped(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.db"
            conn = sqlite3.connect(path)
            conn.execute(
                "CREATE TABLE tickets (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,"
                " description TEXT NOT NULL DEFAULT '', status TEXT NOT NULL,"
                " priority TEXT NOT NULL, project TEXT, position INTEGER NOT NULL DEFAULT 0,"
                " created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            conn.execute(
                "INSERT INTO tickets (title, status, priority, created_at, updated_at)"
                " VALUES ('kept', 'follow_up', 'low', 'then', 'then')"
            )
            conn.commit()
            conn.close()
            database = Database(path)
            try:
                self.assertEqual(database.revisions(), ("legacy", "0001"))
                self.assertTrue(database.needs_upgrade())
                database.upgrade()
                self.assertEqual(database.revisions(), ("0001", "0001"))
            finally:
                database.close()
            with Serving(path) as base:
                [ticket] = call(base, "GET", "/api/tickets")
            self.assertEqual(ticket["title"], "kept")


class CliTest(unittest.TestCase):
    def run_cli(self, *args):
        out = StringIO()
        with redirect_stdout(out):
            main(list(args))
        return out.getvalue()

    def test_migrate_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.db"
            self.assertIn("upgraded to revision 0001", self.run_cli("migrate", "--db", str(path)))
            # --db also works before the command.
            self.assertIn("already at revision 0001", self.run_cli("--db", str(path), "migrate"))


if __name__ == "__main__":
    unittest.main()
