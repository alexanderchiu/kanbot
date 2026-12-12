# Testing by hand

- Try runner changes against a scratch board, giving `kanbot-runner` both `--url` and `--data-dir`: its defaults are the live board and the live worktrees and logs.
- After the fake-`claude` tests pass, try a runner change once with real Claude Code (a small model on a scratch board). The fake can't show permission refusals, which left the first real agent unable to run tests or add its note (#1003, #1078).
- Stop scratch servers by port (`lsof -ti:PORT -sTCP:LISTEN | xargs -r kill`). `pkill -f "kanbot --db …"` also matches the shell running it, which dies with exit 144 (#1019, #1032).
- Check UI changes in a headless browser at desktop and phone widths: the test suite only checks that static files are served and linked. Past agents used throwaway scripts run with `NODE_PATH=$(npm root -g)` (#1019).
- Take `docs/screenshots/` from a scratch board with made-up tickets. They're published with the repo, and the live board holds other projects' work.
- In an isolated subagent worktree, run plain, separate commands from the worktree. Chains, loops, heredocs and `cd` elsewhere get refused.
