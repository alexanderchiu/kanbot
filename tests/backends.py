"""Test databases: each test gets a fresh SQLite file."""

import tempfile
from pathlib import Path

import sqlalchemy as sa


class SqliteBackend:
    """Mixin: self.new_database() returns a fresh SQLite file."""

    def new_database(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return str(Path(tmp.name) / "test.db")

    def sql(self, statement, params=None):
        """Run SQL directly against the test database and return any rows as tuples."""
        engine = sa.create_engine(sa.URL.create("sqlite", database=self.db))
        try:
            with engine.begin() as conn:
                result = conn.execute(sa.text(statement), params or {})
                return [tuple(row) for row in result] if result.returns_rows else []
        finally:
            engine.dispose()
