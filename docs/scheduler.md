# Scheduled jobs

`kanbot-runner` has a small scheduler, so recurring checks run on their own, like cron, without system cron. Each job has a name, an interval in minutes, an on/off switch, the time it last ran and runs next, how its last run went (`ok` or `error`, with a short message) and a short history.

The board stores all of this, in the `jobs` and `job_runs` tables, and the runner reads and reports it through the API. On every pass, every 5 seconds, the runner asks the board for the jobs, runs any that are due, and reports each result. The next run is one interval after the last one ended. Because the times are stored on the board, restarting either service doesn't lose, repeat or bunch up jobs. A new job's first run comes after its interval or 5 minutes, whichever is sooner.

Change a job in the **Activity** tab, or with `PATCH /api/jobs/{name}`:

```sh
curl -s -X PATCH http://127.0.0.1:8787/api/jobs/audit -d '{"interval_minutes": 15}'
curl -s -X PATCH http://127.0.0.1:8787/api/jobs/pickup -d '{"enabled": false}'
curl -s -X PATCH http://127.0.0.1:8787/api/jobs/checkins -d '{"run_now": true}'
```

**Run now** runs the job on the runner's next pass, within a few seconds, even if it's switched off.

## The jobs

### checkins (every 60 minutes)

Asks about assigned tickets that are in progress or blocked and haven't changed for the interval. See [Check-ins](api.md#check-ins). The runner calls `POST /api/checkins`, and the board adds the notes, so agents with the hooks still see the question in their session.

`--checkin-minutes` / `KANBOT_CHECKIN_MINUTES` on the board sets this job's interval when the board first creates it; `0` creates it switched off. After that, the job's own setting wins, so change it in the Activity tab. The check-ins used to run on a thread inside the board; that thread is gone.

### audit (every 30 minutes)

Looks at in-progress tickets that have no agent run queued or going:

- **Assigned to `kanbot-runner`:** the run that held the ticket is over, for example because the runner was stopped mid-run. The audit adds a note and returns the ticket to Follow-up, unassigned, so it can be run again. It waits until the ticket has been untouched for 2 minutes, so it never races a run that's starting or finishing.
- **Assigned to anyone else:** if every agent session linked to the ticket (the sessions in the **Agents** view that claimed it) has ended, or has sent nothing for 12 hours, and the ticket hasn't changed for the interval, the audit adds one note, starting `Audit:`, addressed to the assignee. It doesn't change the ticket. It notes a ticket once per session: it only notes it again after the session has done something since.

Blocked tickets are left alone, even ones `kanbot-runner` holds: an agent blocked them on purpose, and they're waiting on you. The check-ins already ask about them. Done and cancelled tickets are never touched. Tickets in review are not in progress, so they're never touched either.

### ci (every 10 minutes)

For each linked project that's on GitHub and has `.github/workflows/`, reads the latest finished run of each workflow on the base branch with `gh run list`. A failing workflow gets one high-priority ticket in the project, with a link to the run and the end of its log in a note, and it appears in [Needs you](../README.md#what-it-does). When the workflow passes again, a ticket nobody has started is cancelled. Each failed run is ticketed once.

It needs `gh`, signed in with read access to the repository's Actions. A project the token doesn't cover is named in the job's message and skipped. It spends no Claude usage itself, but in a project with **Auto pickup**, the ticket it files is picked up like any other.

### pickup (every 5 minutes)

Queues agent runs for ready tickets, the ones in Follow-up with nothing left to wait for, but only in projects that opted in with **Auto pickup** in the **Projects** tab (`"auto_pickup": true`). It's off by default. Tickets are taken in board order. Pickup skips ideas, tickets that already have a run, and tickets assigned to anyone but `kanbot-runner`, and it adds a note to each ticket it queues.

It queues no more than can start: queued and running runs and reviews count against `KANBOT_RUNNER_MAX`, and the project's queued and running runs against its **Agents at once**.

## Watching it

The **Activity** tab shows whether the runner is alive, the runs going and queued, with why each queued one waits, the reviews going, the jobs with their settings and history, and a feed of recent events. The runner sends a heartbeat on every pass; if the board hasn't heard from it for 30 seconds, the tab says **Runner not running**.
