# Live deploy after merge

Goal: a change merged to `main` of ai-infrastructure reaches the running stacks on this Mac
without anyone asking a session to pull or redeploy. Design and trade-offs:
`docs/live-deploy.md`.

## Steps

1. **Done in this change:** manifest `deploy/live-deploy.toml`, tool `deploy/live-deploy`
   (`status`, `plan`, `sync`, `apply`, `adopt`), and the design doc. Tested read-only against
   the live checkout and on a scratch clone (sync refusals, claim round-trip, dry-run apply).
   `apply --execute` has not run against a live stack yet.
2. **Clean the live checkout (owner).** 14 modified files (qdrant-mcp indexer, docs) and 11
   untracked files from another session block a qdrant-mcp apply and any sync that touches
   them. Their owner commits them to a branch or drops them.
3. **Adopt baselines (owner).** After step 2, confirm the stacks run what `HEAD` holds
   (or redeploy them by hand once), then `deploy/live-deploy adopt --all`.
4. **First real apply.** Pick an `auto` stack (observability) for the first
   `apply --execute`, then one `announce` stack with a heads-up. Fix what breaks.
5. **Merge hook** in `~/Repositories/ai` (`claude/settings.json` hooks, script under
   `hooks/`): `PostToolUse` on Bash `gh pr merge`, confirm the PR state is `MERGED` (an
   `--auto` merge returns before it merges) and that its repository has a live checkout,
   then inject the sync, plan and apply steps. Add the matching rule to `AGENTS.md` and the
   same hook for Copilot CLI. A `feat` commit in that repository.
6. **Poller.** launchd plist template plus install script under `deploy/`, every 5 minutes,
   running `sync` then `apply --auto-only --execute`. First a shadow week that runs only
   `plan --json` into the log, as nas-deploy did; then live.
7. **Visibility.** A `SessionStart` hook prints `status` when something is pending, blocked
   or failed; the poller sends a macOS notification after an hour blocked or pending.
8. **Keep the live checkout deploy-only.** A guard rule in `ask` mode for `Edit` and
   `Write` under `~/Repositories/ai-infrastructure/` (worktrees elsewhere are unaffected),
   so sessions stop leaving edits there. Registry change, so it needs the
   `config:resource-guard` claim.
9. **agentgateway:** mount the config directory instead of `config.yaml` so hot reload
   survives git replacing the file; the auto-restart then stops being needed for it.

## Open questions

- Should the stateless streamable-http backends (context7, flair-mcp, slack-mcp) be `auto`?
  The registry treats `docker:mcp-backends` as ambient, so they are `announce` for now.
- When both the mcpx stack and an SSE backend change in one batch, mcpx restarts twice
  (its own `restart`, then the `post` bounce). Skip the bounce when mcpx was just restarted?
