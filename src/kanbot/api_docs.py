"""The API description served at GET /api, also the list of ticket fields."""

from kanbot.db import PRIORITIES, STATUSES

# New tickets in the UI start from this; agents are asked to follow it too.
DESCRIPTION_TEMPLATE = "Why: \nWhat: \nHow: "

API_DOCS = {
    "description": "Kanbot, a local kanban board. Request and response bodies are JSON.",
    "statuses": list(STATUSES),
    "priorities": list(PRIORITIES),
    "description_template": DESCRIPTION_TEMPLATE,
    "ticket_fields": {
        "title": "string, required on create",
        "description": "string, default ''. Write it as three lines, Why: (the reason), "
        "What: (the deliverable) and How: (the approach), as in description_template.",
        "status": "follow_up | in_progress | blocked | done | cancelled, default follow_up",
        "priority": "high | medium | low, default medium",
        "project": "string or null; project tag, stored lowercase",
        "idea": "boolean, default false; tags the ticket as an idea",
        "created_by": "string or null; who created the ticket, stored lowercase. "
        "Can only be set on create.",
        "assignee": "string or null; who is working on it, stored lowercase",
        "depends_on": "list of ticket IDs that must finish first. PATCH replaces the "
        "whole list. Circular dependencies are rejected.",
        "position": "integer >= 0; index within the column. If omitted, the ticket "
        "is placed by priority.",
    },
    "read_only_fields": {
        "id": "integer",
        "note_count": "integer",
        "blocked_by": "IDs from depends_on that aren't done or cancelled yet",
        "blocks": "IDs of tickets that depend on this one",
        "created_at": "UTC timestamp",
        "updated_at": "UTC timestamp",
        "completed_at": "UTC timestamp set when the ticket moves to done, "
        "cleared if it leaves done; otherwise null",
    },
    "endpoints": {
        "GET /api/tickets": "List tickets in board order. Optional query parameters: "
        "status, project, priority, idea (true or false), assignee, created_by, q "
        "(text search of title and description), ready=true (follow-up tickets with "
        "nothing left to wait for).",
        "POST /api/tickets": "Create a ticket. Returns it with status 201.",
        "GET /api/tickets/{id}": "Fetch one ticket, including its notes and its change "
        "history, newest change first.",
        "POST /api/tickets/{id}/notes": 'Add a note with {"body": "text", "author": '
        '"name"}. Notes are append-only, so use them for progress, handoffs and the '
        "reason a ticket is blocked or cancelled. A note from kanbot is a check-in on "
        "a quiet in-progress or blocked ticket: answer it with a note or a status change. "
        'A note from kanbot-runner starting "Audit:" flags in-progress work whose agent '
        "session has ended: move the ticket on if nobody is working on it.",
        "PATCH /api/tickets/{id}": "Change any ticket fields. To move a ticket, send "
        '{"status": "done"}. To cancel one and keep it on record, send '
        '{"status": "cancelled"}. Add "actor": "name" to record who made the change.',
        "POST /api/tickets/{id}/claim": 'Send {"assignee": "name"} to take a ticket. '
        "Returns 409 if someone else already holds it. Prefer this to setting assignee "
        "with PATCH, which overrides the current holder.",
        "DELETE /api/tickets/{id}": "Delete a ticket permanently.",
        "GET /api/projects": "List project tags in use or linked, with ticket counts and, "
        "when linked, repo_path, base_branch, max_agents, allowed_tools, auto_pickup and "
        "repo_status; "
        "unlinked tags may carry a suggested_path.",
        "GET /api/projects/{name}": "Fetch one project.",
        "PUT /api/projects/{name}": 'Link a project tag to a local git repository: {"repo_path": '
        '"/abs/path", "base_branch": "main", "max_agents": 1, "allowed_tools": "Read Edit", '
        '"auto_pickup": false}. base_branch defaults to the repository\'s current branch. '
        "With auto_pickup, the scheduler's pickup job queues runs for the project's ready "
        "follow-up tickets by itself.",
        "DELETE /api/projects/{name}": "Unlink a project. Its tickets keep their tag.",
        "GET /api/inbox": "What's waiting on the user, as items of {kind, key, ticket_id, title, "
        "project, text, since, can_run}. Kinds: question (a blocked ticket), review, failed (a "
        "run), ci (a failed CI ticket), unclear (no project) and stale (left in "
        "Follow-up for KANBOT_STALE_DAYS; keep it with a note, or cancel it).",
        "POST /api/tickets/{id}/answer": 'Answer a blocked ticket: {"answer": "...", "run": true}. '
        "The answer becomes a note and the ticket returns to Follow-up; with run, an agent is "
        "queued, carrying on the session that asked if Kanbot ran it. web true or false allows or "
        "refuses web access for the ticket's agents, and makes the answer optional.",
        "POST /api/tickets/{id}/run": "Queue an agent run on a ticket whose project is linked. "
        "kanbot-runner picks it up and works on a local branch, kanbot/{id}.",
        "GET /api/runs": "List runs, newest first. Filter with status (comma-separated), "
        "ticket or project.",
        "GET /api/runs/{id}": "Fetch one run.",
        "PATCH /api/runs/{id}": 'Update a run. Send {"status": "stopping"} to stop it; '
        "kanbot-runner reports its progress here.",
        "GET /api/runs/{id}/log": "The end of a run's Claude Code output, as stream-json lines.",
        "GET /api/runs/{id}/transcript": "The run's session as readable entries ({kind, text}: "
        "start, text, tool, output, denied, error, done) and resume, the shell command that "
        "continues the session in a terminal. Pass after=<offset> from the last read to get "
        "only what is new.",
        "GET /api/reviews": "List reviews of agent branches, flagged high-risk ones first. "
        "open=true keeps those still waiting on a decision; also status and ticket.",
        "GET /api/reviews/{id}/diff": "The branch's diff, stat and commits against its base.",
        "GET /api/wiki": "Each linked project's wiki pages (CLAUDE.md, README.md, docs/*.md) "
        "and which template sections its CLAUDE.md lacks.",
        "GET /api/wiki/search": "Full-text search of every wiki page: ?q=words, optional "
        "project. Use it to find shared context before starting work.",
        "GET /api/wiki/{project}/page": "Read one page: ?path=docs/setup.md.",
        "GET /api/wiki/template": "The common CLAUDE.md template, for ?project=name.",
        "POST /api/wiki/{project}/claude-md-ticket": "File a ticket to write or complete the "
        "project's CLAUDE.md from the template.",
        "POST /api/reviews/{id}/decision": 'Decide on a reviewed branch: {"action": "merge"}, '
        '"pull_request", "send_back" or "discard". Meant for the user, from the Reviews tab.',
        "POST /api/agent-events": "Report a Claude Code hook event. Used by the hooks that "
        "kanbot-hooks installs; agents don't call it directly. The reply can carry a "
        "message, such as a check-in question, that the hook shows the agent.",
        "GET /api/agents": "List active agent sessions with their state (working, "
        "needs_input, idle, rate_limited, error), model, ticket, working time, turns, "
        "tool calls and token counts. Add all=true to include ended and stale sessions.",
        "DELETE /api/agents/{session_id}": "Dismiss a session and its subagents.",
        "GET /api/stats": "Ticket statistics: totals, counts per status, and average and "
        "median completion time in seconds (created_at to completed_at, done tickets "
        "only), overall and broken down by_creator, by_assignee, by_project and "
        "by_priority. Rows are sorted by ticket count; name is null for tickets with no "
        "creator, assignee or project. Optional query parameter: project (empty means "
        "no project).",
        "GET /api/events": "Server-sent events: an event named change, with data "
        '{"kinds": ["tickets"]}, ["agents"] or ["activity"] (scheduled jobs), after each '
        "change to the board. Refetch what changed; the stream sends no ticket data.",
        "GET /api/jobs": "List the scheduler's recurring jobs (checkins, audit, ci, pickup) with "
        "enabled, interval_minutes, last_run_at, last_status (ok or error), last_message, "
        "next_run_at, due, run_requested and their last few runs as history. "
        "kanbot-runner runs the due ones.",
        "PATCH /api/jobs/{name}": 'Change a job: {"enabled": false}, {"interval_minutes": 30}, '
        "or {\"run_now\": true} to run it on the runner's next pass, even if it's off.",
        "POST /api/jobs/{name}/runs": 'kanbot-runner reports a job\'s run: {"status": "ok" or '
        '"error", "message": "...", "count": tickets acted on, "started_at", "ended_at"}. '
        "The next run is set one interval after it ended.",
        "POST /api/checkins": 'Run check-ins now: {"minutes": 60} asks about assigned '
        "in-progress and blocked tickets quiet for that long. The checkins job calls it.",
        "POST /api/runner/heartbeat": "kanbot-runner says it's alive, every pass, with its pid "
        "and settings such as max_agents. Doesn't send a change event.",
        "GET /api/debug": "Runtime facts for the Debug tab: database path and file sizes, "
        "schema revision and latest, Kanbot, SQLite and Python versions, the runner's "
        "heartbeat and its data_dir.",
        "GET /api/debug/tables": "Every table in the SQLite file with its row count and "
        "columns (from PRAGMA table_info). Read-only.",
        "GET /api/debug/tables/{name}": "A page of a table's rows, newest first where it has "
        "an id or created_at: page (from 0), per_page (default 100, at most 500), and q to "
        "keep rows where any column contains that text. Unknown tables are a 404. Runs "
        "only SELECTs, on a connection with SQLite's query_only on.",
        "GET /api/debug/search-index": "The wiki's search index: a keyword index (SQLite "
        "FTS5, in memory), not vectors. Whether it's built, when, pages per project, and "
        "each page's project, path, title and body size.",
        "GET /api/debug/search-index/search": "Search the index like the wiki does, ?q=words, "
        "optional project, returning the MATCH expression used and each result's bm25 "
        "score (lower is better).",
        "POST /api/debug/search-index/rebuild": "Rebuild the in-memory search index now.",
        "GET /api/activity": "What's happening: runner (alive if its heartbeat is under 30 "
        "seconds old), active and queued runs with elapsed_seconds and, for queued ones, why "
        "they wait, queued and running reviews, the jobs, and a feed of the last 50 events "
        "from runs, reviews and job runs that acted, newest first.",
    },
}
