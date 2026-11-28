import json
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from backends import SqliteBackend

from kanbot.web import make_server


def make_repo(path, branch="main"):
    path.mkdir(parents=True)

    def run(*args):
        return subprocess.run(
            ["git", "-C", str(path), *args],
            check=True,
            capture_output=True,
        )

    run("init", "-q", "-b", branch)
    run(
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.com",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "start",
    )
    return path


class ProjectsTest(SqliteBackend, unittest.TestCase):
    def setUp(self):
        self.db = self.new_database()
        self.server = make_server(self.db, 0)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.workspace = Path(tmp.name)

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            with error:
                return error.code, json.load(error)

    def test_link_a_tag_to_a_repository(self):
        repo = make_repo(self.workspace / "atlas", branch="trunk")
        self.call("POST", "/api/tickets", {"title": "x", "project": "atlas"})
        self.call("POST", "/api/tickets", {"title": "y", "project": "atlas", "status": "done"})

        status, project = self.call("PUT", "/api/projects/atlas", {"repo_path": str(repo / ".")})
        self.assertEqual(status, 200, project)
        self.assertEqual(project["repo_path"], str(repo.resolve()))
        self.assertEqual(project["base_branch"], "trunk")  # The repository's current branch.
        self.assertEqual((project["max_agents"], project["allowed_tools"]), (1, ""))
        self.assertEqual((project["tickets"], project["open"]), (2, 1))
        self.assertEqual(project["repo_status"], "ok")

        status, project = self.call(
            "PUT",
            "/api/projects/atlas",
            {"max_agents": 2, "allowed_tools": " Read  Bash(uv run pytest:*), Bash(npm test:*)"},
        )
        self.assertEqual(project["max_agents"], 2)
        # Rules with spaces inside them stay whole, one per line.
        self.assertEqual(project["allowed_tools"], "Read\nBash(uv run pytest:*)\nBash(npm test:*)")
        self.assertEqual(project["base_branch"], "trunk")

        repo.rename(self.workspace / "moved")
        self.assertEqual(self.call("GET", "/api/projects/atlas")[1]["repo_status"], "missing")

        self.assertEqual(self.call("DELETE", "/api/projects/atlas")[0], 200)
        project = self.call("GET", "/api/projects/atlas")[1]
        self.assertFalse(project["registered"])
        self.assertIsNone(project["repo_path"])

    def test_bad_settings_are_refused(self):
        repo = make_repo(self.workspace / "atlas")
        plain = self.workspace / "plain"
        plain.mkdir()
        for body, message in [
            ({}, "repo_path"),
            ({"repo_path": "relative/path"}, "absolute"),
            ({"repo_path": str(plain)}, "isn't a git repository"),
            ({"repo_path": str(repo), "base_branch": "nope"}, "no branch nope"),
            ({"repo_path": str(repo), "max_agents": 11}, "max_agents"),
            ({"repo_path": str(repo), "max_agents": "2"}, "max_agents"),
            ({"repo_path": str(repo), "colour": "red"}, "Unknown fields"),
        ]:
            with self.subTest(body=body):
                status, error = self.call("PUT", "/api/projects/atlas", body)
                self.assertEqual(status, 400)
                self.assertIn(message, error["error"])
        self.assertEqual(self.call("DELETE", "/api/projects/atlas")[0], 404)

    def test_unlinked_tags_suggest_a_folder(self):
        atlas = make_repo(self.workspace / "atlas")
        self.call("POST", "/api/tickets", {"title": "x", "project": "atlas"})
        self.call("POST", "/api/tickets", {"title": "y", "project": "nowhere"})
        # An agent session worked in the repository.
        self.call(
            "POST",
            "/api/agent-events",
            {
                "session_id": "s",
                "hook_event_name": "SessionStart",
                "cwd": str(atlas),
            },
        )
        projects = {p["name"]: p for p in self.call("GET", "/api/projects")[1]}
        self.assertEqual(projects["atlas"]["suggested_path"], str(atlas.resolve()))
        self.assertIsNone(projects["nowhere"]["suggested_path"])

    def test_siblings_of_linked_repositories_are_suggested(self):
        first = make_repo(self.workspace / "first")
        second = make_repo(self.workspace / "second")
        self.call("PUT", "/api/projects/first", {"repo_path": str(first)})
        self.call("POST", "/api/tickets", {"title": "y", "project": "second"})
        projects = {p["name"]: p for p in self.call("GET", "/api/projects")[1]}
        self.assertEqual(projects["second"]["suggested_path"], str(second.resolve()))

    def test_base_branch_defaults_to_the_remotes_default(self):
        origin = make_repo(self.workspace / "origin", branch="main")
        clone = self.workspace / "clone"
        subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
        subprocess.run(["git", "-C", str(clone), "switch", "-q", "-c", "feature"], check=True)
        project = self.call("PUT", "/api/projects/atlas", {"repo_path": str(clone)})[1]
        self.assertEqual(project["base_branch"], "main")
