"""The wiki: each linked project's CLAUDE.md, README.md and docs/ pages, read in place.

The pages stay in their repositories, versioned with the code, and agents keep loading
CLAUDE.md as usual. Kanbot lists them, shows them, searches them with SQLite's built-in
full-text search, and checks each CLAUDE.md against a common template. Agents change
pages like any other file, on their branch, so wiki edits go through review too.
"""

import re
import sqlite3
import threading
from pathlib import Path

from kanbot.db import now
from kanbot.errors import ApiError
from kanbot.projects import list_projects
from kanbot.tickets import create_ticket

PAGE_LIMIT = 512 * 1024
PAGES_PER_PROJECT = 200
TEMPLATE = """# {name}

One sentence on what this project is and who it's for.

## Purpose

What problem it solves, and what it deliberately doesn't do.

## Run and test

The commands to run it, test it, lint and format it.

## Layout

Where things live: the main folders and what goes in each.

## Conventions

Rules agents must follow here: style, naming, commit format, what not to touch.

## Decisions

Choices already made, with the reason, so they aren't reopened.

## Gotchas

Things that look wrong but aren't, traps, and known flaky parts.

## Kanbot

Use `"project": "{name}"` for this repository's tickets.
"""
TEMPLATE_SECTIONS = re.findall(r"^## (.+)$", TEMPLATE, re.M)


def page_paths(repo):
    """The wiki pages in a repository, as paths relative to it."""
    repo = Path(repo)
    paths = [name for name in ("CLAUDE.md", "README.md") if (repo / name).is_file()]
    for folder in ("docs", "learnings"):
        docs = repo / folder
        if not docs.is_dir():
            continue
        found = sorted(p for p in docs.rglob("*.md") if p.is_file() and not p.is_symlink())
        paths += [str(p.relative_to(repo)) for p in found]
    return paths[:PAGES_PER_PROJECT]


def title_of(text, fallback):
    match = re.search(r"^#\s+(.+)$", text, re.M)
    return match[1].strip() if match else fallback


def read_text(path):
    with open(path, encoding="utf-8", errors="replace") as page:
        return page.read(PAGE_LIMIT)


def missing_sections(text):
    headings = {h.strip().lower() for h in re.findall(r"^##\s+(.+)$", text, re.M)}
    return [s for s in TEMPLATE_SECTIONS if s.lower() not in headings]


def linked(db):
    return {p["name"]: p for p in list_projects(db) if p["registered"] and p["repo_status"] == "ok"}


def list_wiki(db):
    result = []
    for name, project in sorted(linked(db).items()):
        repo = Path(project["repo_path"])
        pages = []
        for path in page_paths(repo):
            stat = (repo / path).stat()
            text = read_text(repo / path) if path == "CLAUDE.md" else ""
            pages.append(
                {
                    "path": path,
                    "title": title_of(text, path) if text else path,
                    "size": stat.st_size,
                    "modified": stat.st_mtime,
                }
            )
        claude = repo / "CLAUDE.md"
        result.append(
            {
                "project": name,
                "repo_path": str(repo),
                "pages": pages,
                "has_claude_md": claude.is_file(),
                "missing_sections": missing_sections(read_text(claude))
                if claude.is_file()
                else TEMPLATE_SECTIONS,
            }
        )
    return result


def read_page(db, project, path):
    projects = linked(db)
    if project not in projects:
        raise ApiError(404, f"No linked project named {project}.")
    repo = Path(projects[project]["repo_path"])
    # Only pages from the listing, so a path can't reach other files.
    if path not in page_paths(repo):
        raise ApiError(404, f"{project} has no wiki page {path}.")
    text = read_text(repo / path)
    return {"project": project, "path": path, "title": title_of(text, path), "text": text}


class SearchIndex:
    """An in-memory full-text index of every page, rebuilt when a page changes. It's a
    keyword index (SQLite FTS5, ranked by bm25), not a vector store."""

    def __init__(self):
        self.lock = threading.Lock()
        self.conn = None
        self.signature = None
        self.built_at = None

    def refresh(self, projects, force=False):
        files = []
        for name, project in sorted(projects.items()):
            repo = Path(project["repo_path"])
            for path in page_paths(repo):
                files.append((name, path, repo / path, (repo / path).stat().st_mtime))
        signature = [(name, path, mtime) for name, path, _, mtime in files]
        if signature == self.signature and not force:
            return
        conn = sqlite3.connect(":memory:", check_same_thread=False)
        conn.execute(
            "CREATE VIRTUAL TABLE pages USING fts5(project UNINDEXED, path UNINDEXED, title, body)"
        )
        for name, path, full, _ in files:
            text = read_text(full)
            conn.execute(
                "INSERT INTO pages VALUES (?, ?, ?, ?)", (name, path, title_of(text, path), text)
            )
        if self.conn is not None:
            self.conn.close()
        self.conn, self.signature, self.built_at = conn, signature, now()

    def describe(self):
        """What the index holds now, without rebuilding it."""
        with self.lock:
            if self.conn is None:
                return {"built": False, "built_at": None, "pages": [], "by_project": {}}
            rows = self.conn.execute(
                "SELECT project, path, title, length(body) FROM pages ORDER BY project, path"
            ).fetchall()
        pages = [{"project": p, "path": path, "title": t, "size": n} for p, path, t, n in rows]
        by_project = {}
        for page in pages:
            by_project[page["project"]] = by_project.get(page["project"], 0) + 1
        return {"built": True, "built_at": self.built_at, "pages": pages, "by_project": by_project}

    def rebuild(self, projects):
        with self.lock:
            self.refresh(projects, force=True)

    def search(self, projects, query, limit=30, scores=False):
        match = match_expression(query)
        if not match:
            return []
        with self.lock:
            self.refresh(projects)
            rows = self.conn.execute(
                "SELECT project, path, title, snippet(pages, 3, char(2), char(3), ' … ', 24),"
                " bm25(pages) FROM pages WHERE pages MATCH ? ORDER BY rank LIMIT ?",
                (match, limit),
            ).fetchall()
        results = []
        for project, path, title, snippet, score in rows:
            result = {"project": project, "path": path, "title": title, "snippet": snippet}
            if scores:
                # bm25 is negative; the lower, the better the match.
                result["bm25"] = score
            results.append(result)
        return results


def match_expression(query):
    """Each word as a quoted prefix term, so text can't be read as FTS syntax."""
    return " ".join(f'"{word}"*' for word in re.findall(r"\w+", query))


INDEX = SearchIndex()


def search_wiki(db, params):
    query = params.get("q", "")
    projects = linked(db)
    if "project" in params:
        projects = {k: v for k, v in projects.items() if k == params["project"]}
    return INDEX.search(projects, query)


def template(name="project"):
    return {"template": TEMPLATE.format(name=name), "sections": TEMPLATE_SECTIONS}


def ticket_for_claude_md(db, project):
    """File a ticket to write or complete a project's CLAUDE.md from the template."""
    for entry in list_wiki(db):
        if entry["project"] != project:
            continue
        if not entry["missing_sections"]:
            raise ApiError(409, f"{project}'s CLAUDE.md already has every template section.")
        if entry["has_claude_md"]:
            title = "Bring CLAUDE.md up to the Kanbot template"
            what = f"CLAUDE.md gains these sections: {', '.join(entry['missing_sections'])}."
        else:
            title = "Write CLAUDE.md from the Kanbot template"
            what = "A CLAUDE.md with every section of the template, filled in for this repository."
        description = (
            "Why: agents load CLAUDE.md for shared context, and Kanbot's wiki checks it against a"
            " common template.\n"
            f"What: {what}\n"
            "How: read the code, README and docs; write each section briefly and accurately;"
            " leave out what you can't confirm. Template:\n\n" + TEMPLATE.format(name=project)
        )
        return create_ticket(
            db,
            {
                "title": title,
                "description": description,
                "project": project,
                "priority": "low",
                "created_by": "kanbot",
            },
        )
    raise ApiError(404, f"No linked project named {project}.")
