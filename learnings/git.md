# Git

- Push with `git push origin main:master`. Local `main` tracks `origin/master`, so `git push origin main` creates a stray `main` branch on GitHub, and deleting it needs the user's OK (#1032).
- Leave the main checkout clean when you finish. Kanbot refuses to merge agents' branches into a checkout with uncommitted changes (#1003).
- Add a line under `## Unreleased` in `CHANGELOG.md` for any user-visible change. Reviewers flag its absence, and `scripts/release.sh` builds the release notes from it (#1003).
- If you can't read the commit template (runner agents can't, it's outside the worktree), follow `git log`: imperative subject, a body saying why, wrapped at 72, then `Resolves: #N` (#1003).
