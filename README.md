<p align="center"><img src="src/kanbot/static/icon.svg" width="64" height="64" alt=""></p>

<h1 align="center">Kanbot</h1>

<p align="center">A local kanban board for you and your AI coding agents.</p>

> [!CAUTION]
> **This is a completely vibecoded app.** It was written by AI agents, mostly Claude, from conversational requests, with little line-by-line human review. It has tests and has been used daily, but treat it as experimental:
>
> - **No login:** anyone who can reach the port can read, change or delete every ticket. Keep it on `localhost` or a trusted home network.
> - **Not reviewed for security:** no audit or hardening for exposure on the internet has been done.
> - **Keep backups:** by default your data lives in a single SQLite file, and it's backed up automatically on start, but take your own copies too.
> - **No stability promises:** the API and data format may change without notice.
>
> Use it at your own risk.

![The board](docs/screenshots/board.png)

## What it does

Agents create and update tickets through a JSON API while they work, and you watch, edit and steer from a web UI.

- **Needs you:** one tab for what's waiting on you: blocked tickets with an answer box that resumes the agent, reviews, failed runs and failing CI, with a desktop notification for each. Tickets left untouched in Follow-up for two weeks turn up asking whether they're still needed.
- **Columns:** Follow-up, In progress, Blocked and Done, plus a hidden Cancelled column.
- **Tickets:** priorities, project tags, ideas, assignees and creators.
- **Agent coordination:** dependencies, a `ready` filter for work with nothing left to wait on, and claims that stop two agents taking the same ticket.
- **History:** notes for handoffs, and a change history recording who changed what.
- **Stats:** ticket counts and completion times by creator, assignee, project and priority.
- **Agents view:** which Claude Code sessions are working, waiting for your input or stopped by a usage limit, with model, ticket, time, turns and tokens. See [Agent sessions](#agent-sessions).
- **Live updates:** changes appear straight away, without reloading, pushed from the server as server-sent events.
- **Projects:** link each project tag to its git repository on this machine, in the **Projects** tab, so agents run by Kanbot know where to work.
- **Agent runs:** press **Run with agent** on a ticket, and `kanbot-runner` starts Claude Code on it in a separate worktree and local branch. When it finishes, a retro records what it learned in the repo's `learnings/` folder. A second agent then reviews the branch, seeing only the ticket, and the **Reviews** tab shows the diff, flags high-risk changes, and lets you merge, open a pull request, send it back or discard it. See [docs/runner.md](docs/runner.md).
- **Scheduled jobs:** `kanbot-runner` runs recurring jobs itself, without cron: hourly check-ins on quiet tickets, an audit that frees tickets left in progress with no run, and, for projects that opt in, filing tickets when GitHub Actions fails, and picking up ready tickets automatically. See [docs/scheduler.md](docs/scheduler.md).
- **Activity:** one tab showing whether the runner is alive, the runs and reviews going and queued, with why each queued run waits, the jobs, which you can switch, retime or run now, and a feed of recent events.
- **Debug:** a read-only look inside: every SQLite table with its columns and rows, paged and filterable, the wiki's keyword (FTS5) search index with scored test searches, and runtime facts such as the database file, schema revision and runner.
- **Wiki:** each linked project's `CLAUDE.md`, docs and learnings in one place, searchable, and checked against a common template. See [docs/wiki.md](docs/wiki.md).
- **Search and shortcuts:** search, project filters, and `N` and `/` keyboard shortcuts.
- **Local only:** a single Python process on your machine, with the data in one SQLite file and versioned schema migrations. It answers on localhost only.

| Ticket panel | Stats | Agents | Phone |
|---|---|---|---|
| ![Ticket panel](docs/screenshots/ticket.png) | ![Stats](docs/screenshots/stats.png) | ![Agents](docs/screenshots/agents.png) | ![Phone layout](docs/screenshots/phone.png) |

## Quick start

You need [uv](https://docs.astral.sh/uv/). It fetches the right Python for you.

```sh
git clone git@github.com:alexanderchiu/kanbot.git
cd kanbot
uv run kanbot                     # http://127.0.0.1:8787
```

Options: `--port`, `--db` (the SQLite file; the default is `kanban.db` in the folder you start it from), `--backup-dir` and `--checkin-minutes`. Each has a `KANBOT_*` environment variable equivalent; see `--help`. Pending schema migrations are applied at startup, after a backup, or with `kanbot migrate`.

## Ways to run it

- **On your machine, always on:** `./install.sh` installs a systemd user service that starts at login and restarts on failure. Run it again after updating the code: the service doesn't restart itself, and the page is served fresh, so it can get ahead of an old server. Check it with `systemctl --user status kanbot` and `journalctl --user -u kanbot -f`. It stops when you log out, unless you run `loginctl enable-linger`. To remove it, run `systemctl --user disable --now kanbot`, then delete `~/.config/systemd/user/kanbot.service`.

## Using the board

- **Creating tickets:** press `N` or use **New ticket**, or the **+** on a column.
- **Moving tickets:** drag cards between columns and to reorder them.
- **Editing:** click a card to open its panel. There you can edit fields, add notes, manage dependencies, see history, and cancel or delete the ticket.
- **Finding tickets:** press `/` to search by number, text, project, assignee or creator. The **Project** menu and the **Ideas** and **Cancelled** toggles filter the board.
- **Stats:** **Stats** shows counts and completion times, filtered by the same project menu.
- **Agents:** **Agents** lists active Claude Code sessions, most urgent first, and shows a count on the switch when any are waiting for you or stopped by a usage limit. **Show ended** includes finished and stale sessions, which you can dismiss. It needs the hooks described under Agent sessions.
- **Cards:** each card shows its priority, project, assignee, creator, note count, what it's waiting on, and when it was created, or completed once it's done. Links in descriptions and notes are clickable.

## Agent sessions

Install Claude Code hooks with `uv run kanbot-hooks install` to have each session report what it's doing: its state, model, ticket, working time, turns, tool calls and tokens, and whether it's waiting for your input or stopped by a usage limit. Prompts and tool output are never stored. See [docs/agent-hooks.md](docs/agent-hooks.md).

Every hour, the runner's scheduler also asks about assigned tickets that have sat in progress or blocked for an hour without changes. It adds a note asking whether the work is still going, and agents with the hooks see the question in their session. See [Check-ins](docs/api.md#check-ins).

## Backups

When using SQLite, each time the server starts, it copies the database to `backups/` beside it, unless nothing has changed since the last copy, and always before upgrading the database. It keeps the newest 30. To restore one, stop the server and copy a backup over `kanban.db`.

## API

See [docs/api.md](docs/api.md) for the full reference. `GET /api` describes the API in JSON.

## Instructions for agents

Paste this into your `CLAUDE.md` or your agent's instructions:

````markdown
## Task board

Track work on Kanbot, the local kanban board, at http://127.0.0.1:8787. Set `project` to the
current project's name. Run `curl -s http://127.0.0.1:8787/api/projects` to reuse an
existing tag.

- Before creating a ticket, check for a duplicate:
  `curl -s 'http://127.0.0.1:8787/api/tickets?q=login'`
- Starting work (priority is `high`, `medium` or `low`):
  `curl -s http://127.0.0.1:8787/api/tickets -d '{"title": "Fix login bug", "status": "in_progress", "priority": "high", "project": "website", "created_by": "claude-code", "assignee": "claude-code"}'`
- Taking an existing ticket, which fails with a 409 if someone else holds it:
  `curl -s http://127.0.0.1:8787/api/tickets/42/claim -d '{"assignee": "claude-code"}'`
- Recording work for later:
  `curl -s http://127.0.0.1:8787/api/tickets -d '{"title": "Add login tests", "description": "Cover the expired-session case.", "project": "website", "created_by": "claude-code"}'`
- Recording an idea, as opposed to committed work:
  `curl -s http://127.0.0.1:8787/api/tickets -d '{"title": "Try passkey login", "idea": true, "priority": "low", "project": "website", "created_by": "claude-code"}'`
- Finishing work:
  `curl -s -X PATCH http://127.0.0.1:8787/api/tickets/42 -d '{"status": "done", "actor": "claude-code"}'`

- Recording progress, a handoff, or why work is blocked or cancelled:
  `curl -s http://127.0.0.1:8787/api/tickets/42/notes -d '{"body": "Waiting on the API key.", "author": "claude-code"}'`
- Marking work as stuck:
  `curl -s -X PATCH http://127.0.0.1:8787/api/tickets/42 -d '{"status": "blocked", "actor": "claude-code"}'`
- Dropping work that's no longer needed, which keeps the ticket on record:
  `curl -s -X PATCH http://127.0.0.1:8787/api/tickets/42 -d '{"status": "cancelled", "actor": "claude-code"}'`

To find work to pick up, query `ready=true`. Add `"depends_on": [42]` when one ticket must wait for another. `GET /api` describes the full API.
````

## Development

```sh
uv run pytest                     # tests
uv run ruff check                 # lint
uv run ruff format                # format
```

The backend is the `kanbot` package in `src/kanbot/`, with tests in `tests/`. Schema changes are Alembic migrations in `src/kanbot/migrations/versions/`; see [docs/migrations.md](docs/migrations.md). GitHub Actions runs the checks on every push. The UI is plain HTML, CSS and native ES modules in `src/kanbot/static/`: `index.html` is the markup, `css/` and `js/` hold the styles and code split by concern, and the server serves them under `/static/`. There is no build step and nothing to install, so edit a file and reload. Notes for agents working on this repo are in [CLAUDE.md](CLAUDE.md). README screenshots use made-up demo data.

Releases follow [semver](https://semver.org) and are recorded in [CHANGELOG.md](CHANGELOG.md). To cut one, add notes under `## Unreleased`, then run `scripts/release.sh patch`, `minor` or `major`. It runs the checks, bumps the version, dates the changelog, and commits, tags and pushes.

## License

[MIT](LICENSE)
