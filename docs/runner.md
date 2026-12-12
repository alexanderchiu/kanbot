# Agent runs

Kanbot can start Claude Code on a ticket for you. Open a ticket whose project is linked to a repository (see the **Projects** tab) and press **Run with agent**.

`kanbot-runner`, a separate service on this machine that `./install.sh` sets up beside the board, then:

1. claims the ticket for `kanbot-runner` and moves it to In progress;
2. creates a git worktree of the project's repository on a local branch, `kanbot/<ticket>`, starting from the project's base branch. Worktrees live in `~/.local/share/kanbot/worktrees/<project>/<ticket>`, so your own checkout is never touched;
3. starts `claude -p` in the worktree, with the ticket, its notes and these rules as the prompt;
4. when the session ends, records how many commits the branch has, Claude's closing summary and a note on the ticket;
5. if the branch has commits, moves the ticket to **In review** and starts a review.

Before step 4, a run that finished with commits gets a [retro](#retro).

The agent commits on its branch. It never pushes, merges or switches branches. If it needs you, such as for a decision, a download or anything that costs money, it adds a note and sets the ticket to blocked. A run that fails or is stopped puts the ticket back in Follow-up and unassigns it. A second run on the same ticket carries on from the same branch. Before it starts, the runner merges the project's base branch into that branch (`git merge --no-edit`), so the agent works on top of the current base and the branch merges cleanly later. If that merge conflicts, it's left in progress, and the agent is told which files conflict and to resolve them, run the checks and commit the merge before anything else.

## Retro

The runner resumes the agent's session with `/retro`, so agents on later tickets can use what this one learned. The retro:

- writes lessons to `learnings/`, one file per topic, and commits them on the run's branch, so they're reviewed and merged with the change. Run prompts tell agents to read the files that match their task;
- adds a pointer to `learnings/` to the project's `CLAUDE.md` if it has none;
- suggests other improvements, such as a missing check, in a **Retro** note on the ticket. It doesn't apply them.

It can only read, edit `learnings/` and `CLAUDE.md`, and commit. It gets 10 minutes past the run's time limit; cutting it off doesn't fail the run. Runs that fail, are stopped, block the ticket or make no commits get none.

`/retro` is a skill from [mattpocock/skills](https://github.com/mattpocock/skills) (MIT). Copy `skills/engineering/retro` and `skills/productivity/writing-for-agents`, which it uses, to `~/.claude/skills/`. Without them, or to save the extra agent turn, set `KANBOT_RETRO=0`.

## Questions and notifications

An agent that needs you, including when it can't tell what a ticket is asking for, blocks its ticket with a note. It fills in a missing why, what and how itself. A ticket with no project can't be started, so **Needs you** asks which one it is. The **Needs you** tab shows the question: **Answer and run** resumes that agent's session with your answer, on the same branch.

The runner sends a desktop notification, with `notify-send`, for each new item in Needs you: a question, a review waiting, a failed run or failing CI. Several at once, and old tickets, are summed up in one. `KANBOT_NOTIFY=0` turns them off.

## Web access

Agents have no web access unless you give it to a ticket. One that needs it blocks the ticket with a note starting `Needs web access:`, saying what it would look up. In **Needs you**, choose **Allow web access** or **Carry on without it**. Allowing gives that ticket's runs `WebSearch` and `WebFetch`, and no other ticket, review or retro.

This controls Claude's web tools, not the network. The commands an agent may run, including the board's `curl` calls and your project's **Allowed tools**, aren't sandboxed, so treat it as a permission the agent is asked to respect rather than a barrier.

## Reviews

Each branch is reviewed by a fresh Claude Code session that sees only the ticket's title and description, not the first agent's notes or summary, so it judges the change against what was asked. It reads the diff and any files it needs, can't change anything, and rates the change:

- **High risk:** it touches authentication, secrets, payments, data deletion, migrations, dependencies, CI or deployment; it's large or hard to follow; it goes beyond the ticket; or the reviewer found a bug. These are flagged for you, with a count on the **Reviews** tab. A review that fails counts as high risk.
- **Low risk:** a contained change that does what the ticket asks.

Low-risk branches the reviewer approves are merged into the base branch straight away, by the runner, and the ticket moves to Done. Set `KANBOT_AUTO_MERGE=0` to have them wait in Reviews too. If the merge can't happen, for example because your checkout of the base branch has uncommitted changes, the branch waits in Reviews and a note on the ticket says why.

The **Reviews** tab lists branches waiting on you, flagged ones first, with the reviewer's summary and findings and the diff. For each you can:

- **Merge** it into the project's base branch, here on this machine. If the base branch is checked out in your repository, Kanbot merges there, and refuses if you have uncommitted changes. Otherwise it only fast-forwards. The ticket moves to Done, and the branch and worktree are deleted.
- **Open pull request**: push the branch to the repository's remote and open a GitHub pull request with `gh`, for a human review. The ticket stays In review.
- **Send back**: the ticket returns to Follow-up with the findings as a note, and a new run is queued straight away. The branch is kept, so that run carries on from it. Use it too when a merge fails because the branch doesn't merge cleanly: the rerun merges the base branch in first.
- **Discard**: delete the branch and its worktree, and return the ticket to Follow-up.

High-risk branches are never merged or pushed until you choose. A newer run on the same ticket supersedes an older review you hadn't decided on.

## Watching and stopping runs

The ticket panel lists the ticket's runs, with their status, branch, commits and summary. **Stop** ends a run. The session also shows in the **Agents** view, if you've installed the hooks.

Open a run's **Transcript** to see what the agent is doing: what it says, each tool it calls (the command, file or search) and the start of what came back, refusals, and how the session ended. Thinking isn't shown. While the run is going, the transcript follows it every few seconds. **Raw log** shows the end of the stream-json output it's read from. `GET /api/runs/{id}/transcript` serves the same entries; pass `after` with the last read's `offset` to get only what's new.

In a terminal, `kanbot watch <run>` (or `kanbot watch --ticket <ticket>` for its latest run) prints the transcript and follows it until the run ends, then prints the resume command. `--no-follow` prints what's there and exits. It talks to the board at `KANBOT_URL`, or `--url`, default `http://127.0.0.1:8787`.

To join in, copy the command under the transcript, `cd <worktree> && claude --resume <session>`, and run it in a terminal. It opens the agent's session interactively, with its whole conversation, in its worktree on its branch. An agent runs as `claude -p` with no terminal attached, so you can't type into it while it runs: press **Stop** first, then resume. The command is shown until the branch is merged or discarded, which deletes the worktree. Work you commit there stays on the run's branch, `kanbot/<ticket>`. When you're done, **Run with agent** again carries on from it and gets the branch reviewed, or merge it yourself.

## Limits

- `KANBOT_RUNNER_MAX` (default 2): agents running at once across all projects.
- A project's **Agents at once** setting (default 1): agents on that project at once. 0 pauses it.
- `KANBOT_RUN_TIMEOUT_MINUTES` (default 60): runs are stopped after this long.
- `KANBOT_RETRO` (default 1): 0 skips the [retro](#retro).
- `KANBOT_NOTIFY` (default 1): 0 sends no [notifications](#questions-and-notifications).

Set them in `~/.config/kanbot.env` and run `./install.sh`.

## Scheduled jobs

The runner also runs the board's recurring jobs: the hourly check-ins, an audit that frees tickets left in progress with no run, and, for projects that opt in with **Auto pickup**, picking up ready tickets on its own. See [scheduler.md](scheduler.md). The **Activity** tab shows the runner, its runs and reviews, the jobs and recent events.

## Permissions

Agents run without a terminal, so they can't ask you to approve a tool. They may read and edit files in their worktree, run `git status`, `diff`, `log`, `add` and `commit`, and call the board's ticket API. Anything else must be listed in the project's **Allowed tools**, as Claude Code permission rules such as `Bash(uv run pytest:*)`. Other tools are refused, and the agent carries on without them or blocks the ticket.

## The service

Check it with `systemctl --user status kanbot-runner` and `journalctl --user -u kanbot-runner -f`, or in the **Activity** tab, which says **Runner not running** when its heartbeat stops. Restarting it leaves running agents alone: it finds them again by process ID and log file. Run logs are in `~/.local/share/kanbot/runs/`.
