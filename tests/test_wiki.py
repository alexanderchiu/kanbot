import json
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from backends import SqliteBackend

from kanbot.web import make_server
from kanbot.wiki import TEMPLATE, TEMPLATE_SECTIONS


def make_repo(path, files):
    path.mkdir(parents=True)
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text)
    git = ["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "start"], check=True)
    return path


class WikiTest(SqliteBackend, unittest.TestCase):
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
        self.atlas = make_repo(
            self.tmp / "atlas",
            {
                "CLAUDE.md": "# Atlas\n\n## Purpose\n\nMaps.\n\n## Run and test\n\nuv run pytest\n",
                "README.md": "# Atlas readme\n\nThe tile server uses quadkeys.\n",
                "docs/setup.md": "# Setup\n\nInstall the projection library first.\n",
                "learnings/testing.md": "# Testing\n\n- Seed the grid first.\n",
                "secret.txt": "not a page",
            },
        )
        self.beacon = make_repo(self.tmp / "beacon", {"README.md": "# Beacon\n"})
        for name, repo in (("atlas", self.atlas), ("beacon", self.beacon)):
            self.call("PUT", f"/api/projects/{name}", {"repo_path": str(repo)})

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            with error:
                return error.code, json.load(error)

    def test_lists_pages_and_checks_claude_md_against_the_template(self):
        wiki = {entry["project"]: entry for entry in self.call("GET", "/api/wiki")[1]}
        atlas = wiki["atlas"]
        self.assertEqual(
            [p["path"] for p in atlas["pages"]],
            ["CLAUDE.md", "README.md", "docs/setup.md", "learnings/testing.md"],
        )
        self.assertEqual(atlas["pages"][0]["title"], "Atlas")
        self.assertTrue(atlas["has_claude_md"])
        self.assertNotIn("Purpose", atlas["missing_sections"])
        self.assertIn("Gotchas", atlas["missing_sections"])
        self.assertFalse(wiki["beacon"]["has_claude_md"])
        self.assertEqual(wiki["beacon"]["missing_sections"], TEMPLATE_SECTIONS)

    def test_reads_listed_pages_only(self):
        status, page = self.call("GET", "/api/wiki/atlas/page?path=docs/setup.md")
        self.assertEqual((status, page["title"]), (200, "Setup"))
        for path in ("secret.txt", "../beacon/README.md", "/etc/passwd"):
            with self.subTest(path=path):
                query = urllib.parse.quote(path)
                self.assertEqual(self.call("GET", f"/api/wiki/atlas/page?path={query}")[0], 404)
        self.assertEqual(self.call("GET", "/api/wiki/nowhere/page?path=README.md")[0], 404)

    def test_search_finds_words_across_projects_and_follows_edits(self):
        [hit] = self.call("GET", "/api/wiki/search?q=quadkey")[1]
        self.assertEqual((hit["project"], hit["path"]), ("atlas", "README.md"))
        self.assertIn("\x02quadkeys\x03", hit["snippet"])
        # FTS syntax in the query is treated as words.
        self.assertEqual(self.call("GET", '/api/wiki/search?q="OR%20(')[0], 200)
        (self.beacon / "docs").mkdir()
        (self.beacon / "docs" / "notes.md").write_text("Beacons use quadkeys too.\n")
        hits = self.call("GET", "/api/wiki/search?q=quadkeys")[1]
        self.assertEqual({h["project"] for h in hits}, {"atlas", "beacon"})
        only = self.call("GET", "/api/wiki/search?q=quadkeys&project=beacon")[1]
        self.assertEqual([h["project"] for h in only], ["beacon"])

    def test_files_a_ticket_to_write_claude_md(self):
        status, ticket = self.call("POST", "/api/wiki/beacon/claude-md-ticket", {})
        self.assertEqual(status, 201, ticket)
        self.assertEqual(ticket["project"], "beacon")
        self.assertEqual(ticket["title"], "Write CLAUDE.md from the Kanbot template")
        self.assertIn("## Gotchas", ticket["description"])
        self.assertIn('"project": "beacon"', ticket["description"])
        _, partial = self.call("POST", "/api/wiki/atlas/claude-md-ticket", {})
        self.assertIn("Gotchas", partial["description"].split("\n")[1])

        (self.atlas / "CLAUDE.md").write_text(TEMPLATE.format(name="atlas"))
        self.assertEqual(self.call("POST", "/api/wiki/atlas/claude-md-ticket", {})[0], 409)
        template = self.call("GET", "/api/wiki/template?project=atlas")[1]
        self.assertIn('"project": "atlas"', template["template"])
