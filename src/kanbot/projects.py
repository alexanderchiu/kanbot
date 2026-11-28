"""Projects: which local git repository each project tag refers to.

Tickets carry a free-form project tag. Registering a tag here ties it to a repository on
this machine, with the branch agent work starts from, how many agents may work on it at
once, and which tools they may use. The runner reads this to know where to work.
"""

import os
import subprocess
from pathlib import Path

from kanbot.db import now
from kanbot.errors import ApiError

FIELDS = ("repo_path", "base_branch", "max_agents", "allowed_tools", "auto_pickup")
MAX_AGENTS_LIMIT = 10


def split_rules(text):
    """Claude Code permission rules from text: one per line, or separated by spaces or commas
    outside parentheses, since rules such as Bash(uv run pytest:*) contain spaces."""
    rules, current, depth = [], [], 0
    for char in text or "":
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(depth - 1, 0)
        if depth == 0 and (char.isspace() or char == ","):
            if current:
                rules.append("".join(current))
                current = []
            continue
        current.append(char)
    if current:
        rules.append("".join(current))
    return rules


def git(path, *args):
    """Run git in path and return its trimmed output, or None if it fails."""
    try:
        result = subprocess.run(
            ["git", "-C", str(path), *args], capture_output=True, text=True, timeout=10
        )
    except OSError, subprocess.TimeoutExpired:
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def repo_status(path, base_branch=None):
    """Whether path is still a usable repository, for showing next to a project."""
    if not Path(path).is_dir():
        return "missing"
    if git(path, "rev-parse", "--show-toplevel") is None:
        return "not a git repository"
    if (
        base_branch
        and git(path, "rev-parse", "--verify", "--quiet", f"refs/heads/{base_branch}") is None
    ):
        return f"no branch {base_branch}"
    return "ok"


def default_branch(path):
    """The branch the remote calls its default, if it exists here, else the current one."""
    remote = git(path, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    if remote:
        name = remote.removeprefix("origin/")
        if git(path, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}") is not None:
            return name
    return git(path, "symbolic-ref", "--quiet", "--short", "HEAD")


def suggested_path(conn, name, roots):
    """A likely repository for a tag: a working folder an agent session used for it, or
    a folder of the same name beside a registered repository."""
    rows = conn.execute(
        "SELECT DISTINCT cwd FROM agent_sessions WHERE cwd IS NOT NULL ORDER BY cwd"
    ).all()
    candidates = [Path(row["cwd"]) for row in rows]
    candidates += [Path(root) / name for root in roots]
    for candidate in candidates:
        if candidate.name.lower() == name and candidate.is_dir():
            top = git(candidate, "rev-parse", "--show-toplevel")
            if top:
                return top
    return None


def list_projects(db):
    """Every tag in use or registered, with ticket counts and its repository, if any."""
    with db.connect() as conn:
        tags = conn.execute(
            "SELECT project AS name, COUNT(*) AS tickets,"
            " SUM(CASE WHEN status NOT IN ('done', 'cancelled') THEN 1 ELSE 0 END) AS open"
            " FROM tickets WHERE project IS NOT NULL GROUP BY project"
        ).all()
        registered = {row["name"]: dict(row) for row in conn.execute("SELECT * FROM projects")}
        counts = {row["name"]: dict(row) for row in tags}
        roots = {str(Path(p["repo_path"]).parent) for p in registered.values()}
        result = []
        for name in sorted(set(counts) | set(registered)):
            project = {"name": name, "tickets": 0, "open": 0, **counts.get(name, {})}
            if name in registered:
                row = registered[name]
                project.update({field: row[field] for field in FIELDS})
                project["auto_pickup"] = bool(row["auto_pickup"])
                project["registered"] = True
                project["repo_status"] = repo_status(row["repo_path"], row["base_branch"])
            else:
                project.update(dict.fromkeys(FIELDS), auto_pickup=False)
                project["registered"] = False
                project["suggested_path"] = suggested_path(conn, name, roots)
            result.append(project)
    return result


def get_project(db, name):
    for project in list_projects(db):
        if project["name"] == name:
            return project
    raise ApiError(404, f"No project named {name}.")


def validate(name, body, existing):
    if not isinstance(body, dict):
        raise ApiError(400, "Request body must be a JSON object.")
    if unknown := set(body) - set(FIELDS):
        raise ApiError(400, f"Unknown fields: {', '.join(sorted(unknown))}.")
    fields = {field: existing[field] for field in FIELDS} if existing else {}
    fields.update(body)

    path = fields.get("repo_path")
    if not isinstance(path, str) or not path.strip():
        raise ApiError(400, "repo_path must be the path of a local git repository.")
    path = os.path.expanduser(path.strip())
    if not os.path.isabs(path):
        raise ApiError(400, "repo_path must be an absolute path.")
    top = git(path, "rev-parse", "--show-toplevel") if Path(path).is_dir() else None
    if top is None:
        raise ApiError(400, f"{path} isn't a git repository.")
    fields["repo_path"] = top

    branch = fields.get("base_branch")
    if branch is None:
        branch = default_branch(top)
        if branch is None:
            raise ApiError(400, "Couldn't tell the repository's branch; set base_branch.")
    if not isinstance(branch, str) or not branch.strip():
        raise ApiError(400, "base_branch must be a branch name.")
    branch = branch.strip()
    if git(top, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}") is None:
        raise ApiError(400, f"{top} has no branch {branch}.")
    fields["base_branch"] = branch

    agents = fields.get("max_agents", 1)
    if agents is None:
        agents = 1
    if type(agents) is not int or not 0 <= agents <= MAX_AGENTS_LIMIT:
        raise ApiError(400, f"max_agents must be a whole number from 0 to {MAX_AGENTS_LIMIT}.")
    fields["max_agents"] = agents

    tools = fields.get("allowed_tools") or ""
    if not isinstance(tools, str):
        raise ApiError(400, "allowed_tools must be a string of Claude Code tool rules.")
    fields["allowed_tools"] = "\n".join(split_rules(tools))

    if "auto_pickup" in body and not isinstance(body["auto_pickup"], bool):
        raise ApiError(400, "auto_pickup must be true or false.")
    fields["auto_pickup"] = bool(fields.get("auto_pickup"))
    return fields


def save_project(db, name, body):
    """Register a tag's repository, or change its settings."""
    name = name.strip().lower()
    if not name:
        raise ApiError(400, "A project needs a name.")
    stamp = now()
    with db.transaction() as conn:
        existing = conn.execute("SELECT * FROM projects WHERE name = :name", {"name": name}).first()
        fields = validate(name, body, existing)
        params = {**fields, "name": name, "stamp": stamp}
        if existing:
            conn.execute(
                "UPDATE projects SET repo_path = :repo_path, base_branch = :base_branch,"
                " max_agents = :max_agents, allowed_tools = :allowed_tools,"
                " auto_pickup = :auto_pickup, updated_at = :stamp WHERE name = :name",
                params,
            )
        else:
            conn.execute(
                "INSERT INTO projects (name, repo_path, base_branch, max_agents, allowed_tools,"
                " auto_pickup, created_at, updated_at) VALUES (:name, :repo_path, :base_branch,"
                " :max_agents, :allowed_tools, :auto_pickup, :stamp, :stamp)",
                params,
            )
    return get_project(db, name)


def delete_project(db, name):
    """Forget a tag's repository. Its tickets keep their tag."""
    with db.transaction() as conn:
        if not conn.rowcount("DELETE FROM projects WHERE name = :name", {"name": name}):
            raise ApiError(404, f"No project named {name}.")
    return {"deleted": name}
