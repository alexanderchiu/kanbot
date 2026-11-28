"""Read-only views of the board's insides, for the Debug tab.

- Every table in the SQLite file, its columns and row count, and its rows a page at a
  time, with a text filter. Only SELECTs run, on a read connection with SQLite's
  query_only switched on, and table and column names come from sqlite_master and
  PRAGMA table_info, never from the request.
- The wiki's search index: an in-memory SQLite FTS5 keyword index, not vectors.
- Runtime facts: the database file, its schema revision, the version and the runner.
"""

import platform
import sqlite3
from contextlib import contextmanager

from kanbot import __version__
from kanbot.activity import runner_status
from kanbot.db import now
from kanbot.errors import ApiError
from kanbot.wiki import INDEX, linked, match_expression

PER_PAGE = 100
MAX_PER_PAGE = 500
# Values longer than this are cut before they're sent; the grid cuts them further.
VALUE_LIMIT = 64 * 1024


def quote(name):
    """An SQL identifier for a name read from the database itself."""
    return '"' + name.replace('"', '""') + '"'


@contextmanager
def reading(db):
    """A read connection that SQLite itself refuses to write through."""
    with db.connect() as conn:
        conn.execute("PRAGMA query_only = ON")
        try:
            yield conn
        finally:
            conn.execute("PRAGMA query_only = OFF")


def table_names(conn):
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name").all()
    return [row["name"] for row in rows]


def columns_of(conn, table):
    rows = conn.execute(f"PRAGMA table_info({quote(table)})").all()
    return [
        {
            "name": row["name"],
            "type": row["type"],
            "notnull": bool(row["notnull"]),
            "default": row["dflt_value"],
            "pk": bool(row["pk"]),
        }
        for row in rows
    ]


def list_tables(db):
    with reading(db) as conn:
        result = []
        for name in table_names(conn):
            count = conn.scalar(f"SELECT COUNT(*) FROM {quote(name)}")
            result.append({"name": name, "rows": count, "columns": columns_of(conn, name)})
    return result


def cell(value):
    if isinstance(value, bytes):
        return f"<{len(value)} bytes>"
    if isinstance(value, str) and len(value) > VALUE_LIMIT:
        return value[:VALUE_LIMIT] + "…"
    return value


def number(params, name, default, low, high):
    value = params.get(name, str(default))
    if not value.isdigit() or not low <= int(value) <= high:
        raise ApiError(400, f"{name} must be a whole number from {low} to {high}.")
    return int(value)


def table_rows(db, table, params):
    """One page of a table's rows, newest first where it can tell, filtered by q."""
    page = number(params, "page", 0, 0, 10**9)
    per_page = number(params, "per_page", PER_PAGE, 1, MAX_PER_PAGE)
    text = params.get("q", "")
    with reading(db) as conn:
        names = table_names(conn)
        if table not in names:
            raise ApiError(404, f"No table named {table}.")
        table = names[names.index(table)]  # From the database, not the request.
        columns = columns_of(conn, table)
        column_names = [c["name"] for c in columns]
        where, args = "", {}
        if text:
            # Every column as text, matched with LIKE; the text is a bound parameter.
            escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            args["q"] = f"%{escaped}%"
            tests = [f"CAST({quote(c)} AS TEXT) LIKE :q ESCAPE '\\'" for c in column_names]
            where = f" WHERE {' OR '.join(tests)}"
        if "id" in column_names:
            order = f" ORDER BY {quote('id')} DESC"
        elif "created_at" in column_names:
            order = f" ORDER BY {quote('created_at')} DESC"
        else:
            order = " ORDER BY rowid DESC"
        source = f"FROM {quote(table)}{where}"
        total = conn.scalar(f"SELECT COUNT(*) {source}", args)
        select = ", ".join(quote(c) for c in column_names)
        try:
            result = conn.execute(
                f"SELECT {select} {source}{order} LIMIT :limit OFFSET :offset",
                {**args, "limit": per_page, "offset": page * per_page},
            ).all()
        except Exception:
            # Tables without a rowid, such as some virtual tables, keep their own order.
            result = conn.execute(
                f"SELECT {select} {source} LIMIT :limit OFFSET :offset",
                {**args, "limit": per_page, "offset": page * per_page},
            ).all()
    return {
        "table": table,
        "columns": columns,
        "rows": [[cell(row[c]) for c in column_names] for row in result],
        "total": total,
        "page": page,
        "per_page": per_page,
        "order": order.removeprefix(" ORDER BY ") or None,
    }


def runtime(db):
    stamp = now()
    current, head = db.revisions()
    path = db.path
    sizes = {}
    if path is not None:
        for suffix in ("", "-wal", "-shm"):
            part = path.with_name(path.name + suffix)
            if part.exists():
                sizes[part.name] = part.stat().st_size
    with reading(db) as conn:
        runner = runner_status(conn, stamp)
    return {
        "version": __version__,
        "database": str(db),
        "database_bytes": sizes,
        "revision": current,
        "head_revision": head,
        "sqlite_version": sqlite3.sqlite_version,
        "python_version": platform.python_version(),
        "runner": runner,
        "runner_data_dir": runner.get("data_dir"),
        "now": stamp,
    }


def search_index(db):
    state = INDEX.describe()
    state["kind"] = "SQLite FTS5 keyword index, in memory, ranked by bm25. Not a vector store."
    state["linked_projects"] = sorted(linked(db))
    return state


def rebuild_index(db):
    INDEX.rebuild(linked(db))
    return search_index(db)


def search_debug(db, params):
    query = params.get("q", "")
    projects = linked(db)
    if params.get("project"):
        projects = {k: v for k, v in projects.items() if k == params["project"]}
    return {
        "query": query,
        "match": match_expression(query),
        "results": INDEX.search(projects, query, limit=50, scores=True),
    }
