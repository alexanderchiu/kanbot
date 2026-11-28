# Schema migrations

Kanbot's schema is managed with versioned [Alembic](https://alembic.sqlalchemy.org) migrations, in `src/kanbot/migrations/versions/`. The server applies pending migrations when it starts, after taking a backup, and `uv run kanbot migrate` applies them without starting the server. Both are safe to repeat.

A board file from before Alembic is upgraded the old way first, then stamped with the baseline revision, `0001`.

## Writing a migration

1. Change the tables in `src/kanbot/schema.py`.
2. Draft a migration against a scratch database that's at the latest revision. Number it after the last one:

   ```sh
   uv run kanbot migrate --db scratch.db
   KANBOT_DB=scratch.db uv run alembic revision --autogenerate --rev-id 0002 -m "Add due dates"
   ```

3. Read and edit the file it writes in `src/kanbot/migrations/versions/`. Autogenerate misses some changes, such as renames and data updates. Changes run in batch mode, which rebuilds the table, because SQLite can't alter most columns in place.
4. Run `uv run pytest`. The tests apply every migration and fail if the result doesn't match `schema.py`.

Never edit a migration that has already been applied to a database you care about. Write a new one instead.
