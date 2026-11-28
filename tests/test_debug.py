import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from backends import SqliteBackend
from test_wiki import make_repo

from kanbot.debug import reading
from kanbot.web import make_server


class DebugTest(SqliteBackend, unittest.TestCase):
    def setUp(self):
        self.db = self.new_database()
        self.server = make_server(self.db, 0)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            with error:
                return error.code, json.load(error)

    def rows(self, table, **params):
        query = urllib.parse.urlencode(params)
        return self.call("GET", f"/api/debug/tables/{urllib.parse.quote(table)}?{query}")

    def test_runtime_facts(self):
        status, facts = self.call("GET", "/api/debug")
        self.assertEqual(status, 200)
        self.assertEqual(facts["database"], str(Path(self.db).resolve()))
        self.assertGreater(facts["database_bytes"]["test.db"], 0)
        self.assertEqual(facts["revision"], facts["head_revision"])
        self.assertFalse(facts["runner"]["alive"])
        self.call("POST", "/api/runner/heartbeat", {"pid": 1, "data_dir": "/data/runs"})
        self.assertEqual(self.call("GET", "/api/debug")[1]["runner_data_dir"], "/data/runs")

    def test_tables_with_counts_and_columns(self):
        for title in ("one", "two"):
            self.call("POST", "/api/tickets", {"title": title})
        tables = {t["name"]: t for t in self.call("GET", "/api/debug/tables")[1]}
        self.assertIn("alembic_version", tables)
        self.assertEqual(tables["tickets"]["rows"], 2)
        columns = [c["name"] for c in tables["tickets"]["columns"]]
        self.assertEqual(columns[:2], ["id", "title"])
        self.assertTrue(tables["tickets"]["columns"][0]["pk"])

    def test_rows_newest_first_paged_and_filtered(self):
        for i in range(5):
            self.call("POST", "/api/tickets", {"title": f"Ticket {i}", "project": "a_b"})
        self.call("POST", "/api/tickets", {"title": "100% done"})
        status, page = self.rows("tickets", per_page=2)
        self.assertEqual(status, 200)
        title = [c["name"] for c in page["columns"]].index("title")
        self.assertEqual((page["total"], page["order"]), (6, '"id" DESC'))
        self.assertEqual([r[title] for r in page["rows"]], ["100% done", "Ticket 4"])
        second = self.rows("tickets", per_page=2, page=1)[1]
        self.assertEqual([r[title] for r in second["rows"]], ["Ticket 3", "Ticket 2"])
        # The filter matches any column, and LIKE wildcards in it are literal.
        self.assertEqual(self.rows("tickets", q="ticket 1")[1]["total"], 1)
        self.assertEqual(self.rows("tickets", q="%")[1]["total"], 1)
        self.assertEqual(self.rows("tickets", q="a_b")[1]["total"], 5)
        self.assertEqual(self.rows("tickets", q="ab")[1]["total"], 0)
        self.assertEqual(self.rows("tickets", page="x")[0], 400)
        self.assertEqual(self.rows("tickets", per_page="100000")[0], 400)

    def test_unknown_tables_and_injection_are_refused(self):
        for name in ("nope", "tickets; DROP TABLE notes", 'tickets" --', "sqlite_master"):
            status, error = self.rows(name)
            self.assertEqual(status, 404, name)
            self.assertIn("No table", error["error"])
        status, page = self.rows("tickets", q="'; DELETE FROM tickets; --")
        self.assertEqual((status, page["total"]), (200, 0))
        self.call("POST", "/api/tickets", {"title": "still here"})
        self.assertEqual(self.rows("tickets")[1]["total"], 1)

    def test_writes_are_impossible(self):
        self.call("POST", "/api/tickets", {"title": "kept"})
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            for path in ("/api/debug", "/api/debug/tables", "/api/debug/tables/tickets"):
                status, error = self.call(method, path, {"title": "x"})
                self.assertEqual(status, 404, (method, path))
                self.assertIn("read-only", error["error"])
        self.assertEqual(self.rows("tickets")[1]["total"], 1)
        # And the connection the debug views read through refuses writes itself.
        with self.assertRaises(Exception) as caught, reading(self.server.db) as conn:
            conn.execute("DELETE FROM tickets")
        self.assertIn("readonly", str(caught.exception).replace("-", ""))
        self.assertEqual(self.rows("tickets")[1]["total"], 1)
        # The pooled connection goes back writable for the rest of the board.
        self.assertEqual(self.call("POST", "/api/tickets", {"title": "new"})[0], 201)

    def test_search_index(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo = make_repo(
            Path(tmp.name) / "atlas",
            {
                "README.md": "# Atlas\n\nMaps and tiles.\n",
                "docs/tiles.md": "# Tiles\n\nTiles tiles tiles: how tiles are cut.\n",
            },
        )
        self.call("PUT", "/api/projects/atlas", {"repo_path": str(repo)})
        state = self.call("POST", "/api/debug/search-index/rebuild")[1]
        self.assertTrue(state["built"])
        self.assertIn("FTS5", state["kind"])
        self.assertIn("Not a vector store", state["kind"])
        self.assertEqual(state["by_project"], {"atlas": 2})
        paths = {p["path"]: p for p in state["pages"]}
        self.assertEqual(paths["docs/tiles.md"]["title"], "Tiles")
        self.assertGreater(paths["docs/tiles.md"]["size"], 10)
        self.assertIsNotNone(state["built_at"])
        found = self.call("GET", "/api/debug/search-index/search?q=tiles")[1]
        self.assertEqual(found["match"], '"tiles"*')
        results = found["results"]
        self.assertEqual(results[0]["path"], "docs/tiles.md")
        self.assertLessEqual(results[0]["bm25"], results[1]["bm25"])
        self.assertEqual(self.call("GET", "/api/debug/search-index/search?q=")[1]["results"], [])


if __name__ == "__main__":
    unittest.main()
