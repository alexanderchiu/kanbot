# API reference

Kanbot's JSON API. `GET /api` returns a machine-readable summary of the same information.

Request and response bodies are JSON. `curl -d` works as is, because the server doesn't check `Content-Type`.

## Tickets

| Field | Values | Default |
|---|---|---|
| `title` | Non-empty string (required on create) | |
| `description` | String, written as `Why:`, `What:` and `How:` lines (see below) | `""` |
| `status` | `follow_up`, `in_progress`, `in_review`, `blocked`, `done`, `cancelled` | `follow_up` |
| `priority` | `high`, `medium`, `low` | `medium` |
| `project` | String or `null`, stored lowercase | `null` |
| `idea` | `true` or `false`; tags the ticket as an idea | `false` |
| `created_by` | String or `null`, stored lowercase; can only be set on create | `null` |
| `assignee` | String or `null`, stored lowercase | `null` |
| `depends_on` | List of ticket IDs that must finish first; `PATCH` replaces the whole list | `[]` |
| `position` | Integer index within the column, from 0 | Placed by priority |

Tickets also return these read-only fields:

- `id`
- `note_count`
- `blocked_by`: IDs from `depends_on` that aren't `done` or `cancelled` yet.
- `blocks`: IDs of tickets that depend on this one.
- `created_at`: when the ticket was created, in UTC.
- `updated_at`: when the ticket last changed, in UTC.
- `completed_at`: when the ticket moved to `done`, in UTC. It's cleared if the ticket leaves `done`, and is `null` for every other status.

If you don't set `position`, a ticket goes before the first ticket of lower priority in its column, or at the end if there is none. Setting `position` or dragging a card overrides this.

### Descriptions

Write descriptions as three lines, so every ticket says why it exists:

```
Why: Descriptions vary, so the reason for a ticket gets lost.
What: New tickets start from a Why / What / How template.
How: Prefill the description in the UI and publish the template in GET /api.
```

`GET /api` returns this outline as `description_template`, and new tickets in the UI start from it. The server doesn't enforce it.

### Projects

A ticket's `project` is a free-form tag. Linking a tag to a git repository on this machine tells agents run by Kanbot where to work:

```sh
curl -s -X PUT http://127.0.0.1:8787/api/projects/website -d '{"repo_path": "/home/me/website"}'
```

- `repo_path`: the repository, as an absolute path.
- `base_branch`: the branch agent work starts from. It defaults to the remote's default branch, or the current branch if there's no remote.
- `max_agents`: how many agents may work on the project at once, from 0 (paused) to 10. The default is 1.
- `allowed_tools`: Claude Code permission rules for those agents, space-separated, such as `Read Edit Bash(uv run pytest:*)`.
- `auto_pickup`: `true` lets the scheduler's pickup job queue runs for the project's ready tickets by itself. The default is `false`. See [scheduler.md](scheduler.md#pickup-every-5-minutes).

`GET /api/projects` lists every tag in use or linked, with ticket counts. Linked projects carry `repo_status`, which is `ok` unless the folder, repository or branch has gone. Unlinked ones may carry a `suggested_path`: a folder with the tag's name that an agent session worked in, or that sits beside a linked repository. The **Projects** tab in the UI does the same.

### Check-ins

Every hour, the board asks about assigned tickets that are `in_progress` or `blocked` and haven't changed for an hour. It adds a note from `kanbot` addressed to the assignee, asking whether the work is still going, or still blocked. Any change to the ticket answers it: a note, a status change or an edit. A ticket has one open question at a time, so an unanswered one isn't repeated; once answered, the ticket is asked about again after another quiet hour. Unassigned tickets aren't asked about.

Agents with the hooks installed also see the question in their session, if it's about the ticket they're working on. See [agent-hooks.md](agent-hooks.md#check-ins).

Check-ins are the `checkins` job of the scheduler in `kanbot-runner`, which calls `POST /api/checkins` with `{"minutes": 60}`. Change the period, or switch them off, in the **Activity** tab or with `PATCH /api/jobs/checkins`. `--checkin-minutes` or `KANBOT_CHECKIN_MINUTES` (default 60) only sets the period the board first creates the job with; `0` creates it switched off. See [scheduler.md](scheduler.md).

### Scheduled jobs and activity

`GET /api/jobs` lists the scheduler's jobs: `name`, `description`, `enabled`, `interval_minutes`, `last_run_at`, `last_status` (`ok` or `error`), `last_message`, `next_run_at`, `run_requested`, `due` and `history`, the last five runs. `PATCH /api/jobs/{name}` takes `enabled`, `interval_minutes` (1 to 10080) and `run_now`. kanbot-runner reports each run with `POST /api/jobs/{name}/runs`, and checks in every pass with `POST /api/runner/heartbeat`.

`GET /api/activity` is what the **Activity** tab shows: `runner` (`alive`, `seen_at`, `age_seconds`, `pid`, `max_agents`, `data_dir` and its other settings), `runs` (queued and going, with `elapsed_seconds` and, for queued runs, `waiting`, such as `waits for #12`, `project limit (1 at once)`, `runner limit (2 at once)` or `runner not running`), `reviews` (queued and going), `jobs`, and `feed`: the last 50 events, newest first, each with `at`, `kind` (`run`, `review` or `job`), `event`, `text` and, for runs and reviews, `ticket_id`, `ticket_title` and `project`.

## API

| Request | Purpose |
|---|---|
| `GET /api` | API description, in JSON |
| `GET /api/tickets` | List tickets in board order; filter with `status`, `project`, `priority`, `idea`, `assignee`, `created_by`, `q`, `ready` |
| `POST /api/tickets` | Create a ticket |
| `GET /api/tickets/{id}` | Get a ticket, including its notes and change history |
| `PATCH /api/tickets/{id}` | Change or move a ticket; add `"actor": "name"` to record who did it |
| `POST /api/tickets/{id}/notes` | Add a note with `{"body": "text", "author": "name"}` |
| `POST /api/tickets/{id}/claim` | Take a ticket with `{"assignee": "name"}`; returns 409 if someone else holds it |
| `DELETE /api/tickets/{id}` | Delete a ticket permanently |
| `GET /api/projects` | List project tags with ticket counts |
| `GET /api/stats` | Ticket counts and average and median completion time, overall and by creator, assignee, project and priority; filter with `project` |
| `GET /api/events` | A stream of server-sent events, one after each change (see below) |
| `GET /api/inbox` | What's waiting on you (see below) |
| `POST /api/tickets/{id}/answer` | Answer a blocked ticket with `{"answer": "...", "run": true}` |
| `GET /api/jobs` | The scheduler's jobs, with settings, last result and history |
| `PATCH /api/jobs/{name}` | Switch a job on or off, change its interval, or ask it to run now |
| `GET /api/activity` | Runner status, runs and reviews in flight, jobs and recent events |
| `GET /api/debug` | Runtime facts: database file and size, schema revision, versions, runner |
| `GET /api/debug/tables` | Every SQLite table with its row count and columns |
| `GET /api/debug/tables/{name}` | A page of a table's rows; `page`, `per_page` (up to 500) and `q`, a filter on any column |
| `GET /api/debug/search-index` | The wiki's FTS5 keyword index: built when, and its pages |
| `GET /api/debug/search-index/search` | Search the index with `q`, showing each match's bm25 score |
| `POST /api/debug/search-index/rebuild` | Rebuild the search index now |

An empty `project` or `assignee` filter lists tickets without one, so `assignee=` finds unassigned work. Use `ready=true` to list follow-up tickets with nothing left to wait for. Circular dependencies are rejected, and a dependency doesn't move or lock a ticket: it only shows what the ticket is waiting on.

`GET /api/events` keeps the connection open and sends an event named `change` after each successful write, such as `data: {"kinds": ["tickets"]}`. The kinds are `tickets`, `agents` and `activity` (the scheduler's jobs). A burst of changes arrives as one event. The event carries no ticket data, so refetch what you need. The UI uses it to update straight away. Try it with `curl -N http://127.0.0.1:8787/api/events`.

Every change to a ticket's fields is recorded in its history, except reordering. History starts from when this feature was added, and deleting a ticket deletes its history.

`GET /api/stats` returns `total`, `open`, `by_status`, `avg_completion_seconds` and `median_completion_seconds`, then `by_creator`, `by_assignee`, `by_project` and `by_priority`. Each breakdown row has `name`, `tickets`, `open`, `done`, `cancelled`, `avg_completion_seconds` and `median_completion_seconds`, and rows are sorted by ticket count. A `name` of `null` collects tickets with no creator, assignee or project. Completion time runs from `created_at` to `completed_at` for done tickets; it is `null` when nothing has completed, and tickets with an unreadable or negative duration are left out of the time figures. Tickets moved to Done before completion tracking was added use their last-updated time as `completed_at`. The UI shows this under the Stats switch in the header (`#stats`).

The **Debug** tab (`#debug`) uses the `/api/debug` endpoints. They're read-only: they only run SELECTs, on a read connection with SQLite's `query_only` switched on, table and column names come from the database itself rather than the request, unknown tables are refused with 404, and the filter is a bound `LIKE` parameter. The one POST rebuilds the wiki's in-memory search index, which is a keyword index (SQLite FTS5, ranked by bm25), not a vector store; it changes nothing on the board.

`GET /api/inbox` returns `items`, each with `kind`, `key`, `ticket_id`, `title`, `project`, `text`, `since` and `can_run`. The kinds are `question` (a blocked ticket that isn't only waiting on another ticket), `review` (a reviewed branch with nothing decided), `failed` (a Follow-up ticket whose latest run failed), `ci` (an open ticket the CI watch filed), `unclear` (a Follow-up ticket, not an idea, with no project) and `stale` (a Follow-up ticket unchanged for `KANBOT_STALE_DAYS`, default 14, `0` off). Keep a stale ticket by adding a note, or cancel it.

Answering adds the answer as a note from `user` and returns the ticket to Follow-up, unassigned. With `"run": true` it also queues a run; if Kanbot ran the ticket before, that run resumes the same Claude Code session, so the agent keeps what it had worked out.

`"web": true` lets the ticket's agents use `WebSearch` and `WebFetch`, and `false` refuses; either makes `answer` optional. A ticket's `web_access` shows the choice, and only this endpoint sets it.

API errors return a 4xx or 5xx status with `{"error": "message"}`.
