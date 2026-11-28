# Agent runs

Kanbot can start Claude Code on a ticket for you. Open a ticket whose project is linked to a repository (see the **Projects** tab) and press **Run with agent**.

`kanbot-runner`, a separate service on this machine that `./install.sh` sets up beside the board, then:

1. claims the ticket for `kanbot-runner` and moves it to In progress;
2. creates a git worktree of the project's repository on a local branch, `kanbot/<ticket>`, starting from the project's base branch. Worktrees live in `~/.local/share/kanbot/worktrees/<project>/<ticket>`, so your own checkout is never touched;
3. starts `claude -p` in the worktree, with the ticket, its notes and these rules as the prompt;
4. when the session ends, records how many commits the branch has, Claude's closing summary and a note on the ticket.

The agent commits on its branch. It never pushes, merges or switches branches. If it needs you, such as for a decision, a download or anything that costs money, it adds a note and sets the ticket to blocked. A run that fails or is stopped puts the ticket back in Follow-up and unassigns it. A second run on the same ticket carries on from the same branch.

## Watching and stopping runs

The ticket panel lists the ticket's runs, with their status, branch, commits, summary and log. **Stop** ends a run. The session also shows in the **Agents** view, if you've installed the hooks.

## Limits

- `KANBOT_RUNNER_MAX` (default 2): agents running at once across all projects.
- A project's **Agents at once** setting (default 1): agents on that project at once. 0 pauses it.
- `KANBOT_RUN_TIMEOUT_MINUTES` (default 60): runs are stopped after this long.

Set them in `~/.config/kanbot.env` and run `./install.sh`.

## Permissions

Agents run without a terminal, so they can't ask you to approve a tool. They may read and edit files in their worktree, run `git status`, `diff`, `log`, `add` and `commit`, and call the board's ticket API. Anything else must be listed in the project's **Allowed tools**, as Claude Code permission rules such as `Bash(uv run pytest:*)`. Other tools are refused, and the agent carries on without them or blocks the ticket.

## The service

Check it with `systemctl --user status kanbot-runner` and `journalctl --user -u kanbot-runner -f`. Restarting it leaves running agents alone: it finds them again by process ID and log file. Run logs are in `~/.local/share/kanbot/runs/`.
