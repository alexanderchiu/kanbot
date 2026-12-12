# Changelog

All notable changes to Kanbot. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html). Until 1.0.0, minor versions may include breaking changes to the API or data.

## Unreleased

### Removed

- Postgres and Supabase support, `kanbot copy-db`, `--no-migrate` and the Supabase migrations job in CI. Kanbot stores its data in a local SQLite file only, and depends on SQLAlchemy and Alembic, no longer psycopg.
- Docker, the Synology deploy script and its docs, and `--host` and `--allowed-hosts`: the server answers on 127.0.0.1 only.

### Added

- **Needs you** tab, `GET /api/inbox` and `POST /api/tickets/{id}/answer`: blocked tickets, reviews, failed runs and failing CI in one place. Answering a question can resume the agent's session (migration 0006). Follow-up tickets unchanged for `KANBOT_STALE_DAYS` (14) ask whether they're still needed.
- Desktop notifications from `kanbot-runner` for new Needs you items (`KANBOT_NOTIFY=0` turns them off).
- Web access per ticket (migration 0007): an agent asks, you allow it in Needs you, and that ticket's runs get `WebSearch` and `WebFetch`.
- `ci` job: files a ticket when a GitHub Actions workflow fails on a linked project's base branch.
- Retro: a run that finishes with commits is resumed with `/retro`, which records lessons in the repository's `learnings/` folder for later agents, and suggests other improvements in a note on the ticket. The wiki shows `learnings/` pages. `KANBOT_RETRO=0` turns it off. See [docs/runner.md](docs/runner.md#retro).
- Projects: link project tags to local git repositories, in a new **Projects** tab and `/api/projects/{name}`.
- Agent runs: **Run with agent** on a ticket queues a run, and the new `kanbot-runner` service starts Claude Code on it in a git worktree on a local branch, `kanbot/<ticket>`, then records the commits and summary. See [docs/runner.md](docs/runner.md).
- Blind reviews: a fresh agent session reviews each finished branch, seeing only its ticket, and rates it low or high risk. A new **In review** status and **Reviews** tab show the diff and findings, flag high-risk branches, and let you merge, open a pull request, send back or discard. Low-risk branches the reviewer approves are merged automatically (`KANBOT_AUTO_MERGE=0` turns that off).
- **Debug** tab and read-only `/api/debug` endpoints: every SQLite table with row counts and columns, its rows newest first, 100 a page, with a filter on any column; the wiki's FTS5 keyword search index with its pages, when it was built, a **Rebuild now** button and test searches showing bm25 scores; and runtime facts (database file and size, schema revision, versions, runner heartbeat and data dir).
- Wiki: a **Wiki** tab and `/api/wiki` show and search every linked project's `CLAUDE.md`, `README.md` and `docs/` pages, check each `CLAUDE.md` against a common template, and file tickets to fill the gaps. See [docs/wiki.md](docs/wiki.md).
- Hourly check-ins: the board adds a note asking about assigned tickets that have sat in progress or blocked for an hour without changes, and agents with the hooks see the question in their session.
- Scheduled jobs in `kanbot-runner`: `checkins`, `audit` (returns kanbot-runner's in-progress tickets that have no run to Follow-up, and flags in-progress work whose agent session ended) and `pickup` (queues runs for ready tickets in projects with the new **Auto pickup** setting, within the agent limits). Each has an interval, an on/off switch, last and next run, last result and history, stored by the board (`/api/jobs`, migration 0005). See [docs/scheduler.md](docs/scheduler.md). `--checkin-minutes` / `KANBOT_CHECKIN_MINUTES` now sets the check-in job's first interval; the check-in thread in the server is gone.
- **Activity** tab and `GET /api/activity`: whether the runner is alive (from a heartbeat it sends each pass), the runs and reviews going and queued, with why each queued run waits, a Stop button, the jobs with on/off, interval and **Run now**, and a feed of the last 50 events.

### Changed

- A run on a ticket that already has a branch first merges the project's base branch into it, so the agent works on top of the current base. If that conflicts, the merge is left in progress and the agent is told which files to resolve before anything else.
- **Send back** on a review now queues a new run straight away, which also covers branches that didn't merge cleanly.
- New look: a light theme in the Archivo typeface (self-hosted), ink on white with hairline rules, condensed numerals for the title, counts and stats, and hi-vis yellow for work in progress.

## [0.2.0] - 2026-11-08

### Added

- Agent session tracking from Claude Code hooks, with a `kanbot-hooks` command to install them. Sessions report their state, model, ticket, working time, turns, tool calls and best-effort token counts. See [docs/agent-hooks.md](docs/agent-hooks.md).
- Agents view: live list of agent sessions by state, with a header badge for sessions waiting on you or a usage limit.
- `GET /api` and `kanbot --version` report the version.
- `deploy/deploy-synology.sh` has `--check`, `--dry-run`, `--ref` and `--port`, and waits for a health check after deploying.
- Release script and this changelog.
- Supabase and other Postgres databases, chosen with `--db` or `KANBOT_DATABASE_URL`. SQLite stays the default. See [docs/supabase.md](docs/supabase.md).
- Versioned Alembic migrations, applied at startup or with `kanbot migrate`. `--no-migrate` (`KANBOT_MIGRATE=0`) leaves migrations to CI and only checks the schema.
- `kanbot copy-db SOURCE TARGET` copies a whole board into a new, empty database, keeping IDs and timestamps.
- GitHub Actions workflow: lint and tests on SQLite and Postgres on every push, then Supabase migrations on `master`.
- Live updates: the server streams change events on `GET /api/events`, so the board, stats and agents views update straight away instead of polling every 3 seconds. With Postgres, servers sharing a database hear each other's changes through `LISTEN`/`NOTIFY`.
- Ticket descriptions follow a Why / What / How outline. New tickets in the UI start from it, and `GET /api` returns it as `description_template`.

### Changed

- The backend is now the `kanbot` package in `src/kanbot/`. It runs with `uv run kanbot`, is tested with pytest and is linted with ruff.
- The UI is split into CSS files and native ES modules, served under `/static/`, still with no build step.
- Fewer round trips to a remote database: no connection ping before each request, and reads that need several queries, such as opening a ticket, send them in one round trip on Postgres.
- The server now depends on SQLAlchemy, Alembic and psycopg. Existing SQLite files are upgraded and stamped with the first migration on start.
- The default database is `kanban.db` in the folder you start Kanbot from, rather than next to the code.

### Fixed

- Agent sessions no longer flicker, show phantom subagents, or vanish when a project filter is set.
- `docs/synology.md` wrongly said `curl` clients skip the host check.

## [0.1.0] - 2026-11-08

First version, built over two days of conversation with AI agents.

### Added

- Board with Follow-up, In progress, Blocked and Done columns, plus a hidden Cancelled column, with drag and drop.
- Tickets with priority, project, idea flag, creator, assignee, dependencies, notes and change history.
- JSON API for agents, including claims, a `ready` filter and circular-dependency checks.
- Stats view with completion times by creator, assignee, project and priority.
- Search, filters, keyboard shortcuts, live updates and a ticket side panel.
- Backups on start, a systemd user service with an install script, and Docker and Synology deployment.
