"""Database access for the board's SQLite file, with Alembic migrations."""

import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory

from kanbot import legacy
from kanbot.schema import PRIORITIES, STATUSES

__all__ = ["PRIORITIES", "STATUSES", "RESOLVED_STATUSES", "Database", "now"]

RESOLVED_STATUSES = ("done", "cancelled")
BACKUPS_KEPT = 30
# The YYYYmmdd-HHMMSS stamp in a backup's name, as a glob.
BACKUP_STAMP = f"{'[0-9]' * 8}-{'[0-9]' * 6}"
# The revision an unversioned SQLite file matches once legacy.upgrade has run on it.
BASELINE = "0001"


def now():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def database_url(target):
    """Turn a file path, or a sqlite:/// URL, into a SQLAlchemy URL."""
    target = str(target)
    if "://" not in target:
        return sa.URL.create("sqlite", database=str(Path(target).resolve()))
    url = sa.make_url(target)
    if url.get_backend_name() != "sqlite":
        raise ValueError(f"Kanbot only stores data in SQLite, not {url.get_backend_name()}.")
    return url


class Conn:
    """A connection that runs plain SQL with :named parameters and returns mappings."""

    def __init__(self, connection):
        self.connection = connection

    def execute(self, sql, params=None):
        return self.connection.execute(sa.text(sql), params or {}).mappings()

    def executemany(self, sql, rows):
        if rows:
            self.connection.execute(sa.text(sql), rows)

    def rowcount(self, sql, params=None):
        """Run a statement and return how many rows it changed."""
        return self.connection.execute(sa.text(sql), params or {}).rowcount

    def scalar(self, sql, params=None):
        return self.connection.execute(sa.text(sql), params or {}).scalar()

    def fetch_many(self, *queries):
        """Run several (sql, params) reads and return a list of rows for each."""
        return [self.execute(sql, params).all() for sql, params in queries]


class Database:
    def __init__(self, target):
        self.url = database_url(target)
        self.engine = sa.create_engine(self.url, connect_args={"timeout": 10})
        sa.event.listen(self.engine, "connect", _sqlite_connect)
        sa.event.listen(self.engine, "begin", _sqlite_begin)

    @property
    def path(self):
        """The database file, or None for an in-memory database."""
        return Path(self.url.database) if self.url.database else None

    def __str__(self):
        return str(self.path) if self.path else str(self.url)

    def close(self):
        self.engine.dispose()

    @contextmanager
    def connect(self):
        """A connection for reads."""
        with self.engine.connect() as connection:
            yield Conn(connection)

    @contextmanager
    def transaction(self):
        """A transaction that holds SQLite's write lock (BEGIN IMMEDIATE), so concurrent
        agents can't interleave changes such as column renumbering."""
        connection = self.engine.connect().execution_options(kanbot_write=True)
        with connection, connection.begin():
            yield Conn(connection)

    def alembic_config(self, connection=None):
        config = Config()
        config.set_main_option("script_location", str(resources.files("kanbot") / "migrations"))
        config.attributes["connection"] = connection
        return config

    def revisions(self):
        """The current and latest revisions. Current is None for a new database, and
        "legacy" for a SQLite file from before Alembic."""
        head = ScriptDirectory.from_config(self.alembic_config()).get_current_head()
        with self.engine.connect() as connection:
            current = MigrationContext.configure(connection).get_current_revision()
            if current is None and sa.inspect(connection).has_table("tickets"):
                current = "legacy"
        return current, head

    def needs_upgrade(self):
        current, head = self.revisions()
        return current != head

    def upgrade(self):
        """Bring the schema up to date. Safe to run on every start."""
        if self.revisions()[0] == "legacy":
            legacy.upgrade(self.path)
            with self.transaction() as conn:
                command.stamp(self.alembic_config(conn.connection), BASELINE)
        with self.transaction() as conn:
            command.upgrade(self.alembic_config(conn.connection), "head")

    def backup(self, backup_dir, keep=BACKUPS_KEPT, force=False):
        """Copy the database into backup_dir, unless it's unchanged since the last copy."""
        db = self.path
        if db is None or not db.exists():
            return None
        backup_dir = Path(backup_dir)
        backup_dir.mkdir(parents=True, exist_ok=True)
        # Dated backups only: named copies such as {stem}-before-*.db would sort after them.
        pattern = f"{db.stem}-{BACKUP_STAMP}.db"
        existing = sorted(backup_dir.glob(pattern))
        if not force and existing and existing[-1].stat().st_mtime >= db.stat().st_mtime:
            return None

        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        target = backup_dir / f"{db.stem}-{stamp}.db"
        source, copy = sqlite3.connect(db, timeout=10), sqlite3.connect(target)
        try:
            source.backup(copy)
        finally:
            source.close()
            copy.close()
        for old in sorted(backup_dir.glob(pattern))[:-keep]:
            old.unlink()
        return target


def _sqlite_connect(dbapi_connection, _record):
    # Let the begin listener issue BEGIN itself, instead of the sqlite3 module.
    dbapi_connection.isolation_level = None


def _sqlite_begin(connection):
    write = connection.get_execution_options().get("kanbot_write")
    connection.exec_driver_sql("BEGIN IMMEDIATE" if write else "BEGIN")
