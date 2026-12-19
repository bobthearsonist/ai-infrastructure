# Deploying merged changes to the live stacks

`~/Repositories/ai-infrastructure` is the checkout the running stacks on this Mac are
deployed from: the compose projects under `mcps/`, `platform/` and `gateways/` run with it
as their working directory, and the launchd host bridges render their plists from it. A
change is live only after `main` is in that checkout **and** the affected stack has been
redeployed. This page covers how that happens without anyone asking for it, and why it is
built this way.

## The tool: `deploy/live-deploy`

One script holds the deploy logic. Every trigger below calls it, so the decision of what to
restart, and whether it is safe to, lives in one place.

| Command | What it does | Changes anything |
|---|---|---|
| `status [--fetch] [--json]` | Checkout vs. `origin/main`, dirty files, and per stack what is pending or blocked | no |
| `plan [--fetch] [--json]` | `status`, plus the exact commands an apply would run | no |
| `sync` | Fetch, then fast-forward the checkout to `origin/main` | the checkout |
| `apply [STACK...]` | Without `--execute`, a dry run. With it, deploy the checkout's `HEAD` to the stacks it changed | running stacks |
| `adopt STACK... \| --all` | Record the checkout's `HEAD` as what a stack is running (baseline) | state file only |

[`deploy/live-deploy.toml`](../deploy/live-deploy.toml) maps repo paths to stacks. Each stack
has a `kind` (`compose`, or `command` for launchd bridges and installers), the Guard `keys` an
apply claims, a `policy`, and optional `restart` and `post` steps. The file's header explains
every field.

State lives outside the repository in `~/.local/state/live-deploy/`: the last commit deployed
to each stack, the result of the last apply, and an append-only `live-deploy.log`. Without a
baseline the tool assumes `HEAD` is deployed and says so; `adopt` records one.

### What `sync` refuses

`sync` runs only `git merge --ff-only`, so it never creates a merge commit or rewrites
anything. It refuses, exit 3, naming the files, when:

- the checkout is not on `main`, or a merge or rebase is in progress;
- `HEAD` is not an ancestor of `origin/main`: local commits, or a force-push such as the
  history rewrite of 2026-12-19. A human reconciles that;
- uncommitted or untracked files (another session's edits) touch a file `main` changed.
  Edits elsewhere survive the fast-forward untouched. This replaces the
  `git restore --source=origin/main <files>` workaround, which moved files without moving
  `HEAD` and left the checkout drifting;
- `main` adds a file that already exists here untracked or gitignored, because git
  overwrites ignored files without asking.

### What `apply` refuses or adds

The compose project's working directory and config files come from the labels of the running
containers, so a stack started with an extra file (context-lens runs with
`docker-compose.baked.yml`) is redeployed with the same files. Per stack, apply:

- **blocks** when the stack has uncommitted edits: deploying would ship someone's
  unfinished work along with `main`;
- **blocks** when the project runs from somewhere other than this checkout, or is not
  running. It never starts a stack that was stopped;
- **blocks** `manual` stacks and prints that they need a person, and blocks `announce`
  stacks until `--announced` is passed (see policies below);
- runs `docker compose up -d --build`, which recreates only containers whose image or
  config changed;
- **restarts** every service that bind-mounts a changed file as a single file. Git replaces
  a file by writing a new inode, so such a container keeps reading the old file: this is
  why agentgateway's hot reload of `config.yaml` stops after a pull. The services are found
  with `docker inspect`, not listed by hand. Files a service reads only at startup through a
  directory mount (mcpx's `app.yaml`) are listed in `restart`;
- runs `post` steps once per batch. Backends that mcpx reaches over SSE (memory, paperless,
  qdrant-mcp, neko, playwright, amazon-orders) leave mcpx holding a dead session after they
  restart, so they bounce mcpx. Three of them changed in one merge bounce it once.

An apply takes one exclusive claim on the union of its stacks' keys plus
`checkout:ai-infrastructure` through `resource_room.py`, so it cannot run under another
session's claim, and a poller and an agent never deploy at the same time. The resource guard
reads command text and cannot see the `docker` commands inside the script; the script
claiming for itself is what keeps it inside the coordination rules. A batch is all or
nothing: if any step fails, every stack in it keeps its old baseline and the next apply
retries it.

### Policies

| Policy | Who applies it | Stacks |
|---|---|---|
| `auto` | anyone, including an unattended poller | observability, context-lens, reverse-proxy, watchtower, adb-mcp, browser-use, fantastical |
| `announce` | a session that has sent other sessions a heads-up and heard "ready", or the user, with `--announced` | mcpx, agentgateway, every MCP backend behind mcpx, qdrant-mcp, neko, playwright, amazon-orders |
| `manual` | a person, following the stack's README | playwright-chrome (installs a launcher into `~/.local/bin`), graphify hooks |

`announce` follows the machine's resource rules: `docker:mcpx`, `docker:mcp-backends`,
`docker:qdrant-mcp` and the browser keys are ambient, so a change needs an exclusive claim
**and** a heads-up, and only a session can send the heads-up.

## How a merge reaches the stacks

Three triggers call the same tool, each catching what the one before misses. **None of them
is installed yet.** Until they are, the session that merges runs
`deploy/live-deploy sync && deploy/live-deploy plan` in the live checkout and applies what it
lists.

1. **The merging session (primary).** A Claude Code `PostToolUse` hook on `gh pr merge`
   checks whether the PR merged into a repository with a live checkout, and if so tells the
   session to run `sync`, then `plan`, then `apply`, sending the heads-up first for
   `announce` stacks. The merging session knows what it changed and can message other
   sessions, so it can deploy everything, ambient stacks included, right away.
2. **A launchd poller (backstop).** Every 5 minutes, as nas-deploy does on the NAS:
   `sync`, then `apply --auto-only --execute`. It catches merges made in the GitHub UI, by
   auto-merge after the session ended, or from clients without the hook. It never applies
   an `announce` stack and never retries a blocked one; it reports them.
3. **Visibility.** A `SessionStart` hook in the ai-infrastructure workspace prints
   `status` when something is pending, blocked or failed, so the next session sees it
   without being asked, and the poller sends a macOS notification when a stack has been
   blocked or pending for more than an hour.

## Options considered

| | Catches every merge | Surprise restarts | Other sessions' dirty edits | Claims and heads-up | Failure visibility |
|---|---|---|---|---|---|
| Rule + skill only | No: depends on the agent remembering, which is the failure being fixed | None | Agent's judgment | Agent does both | In the session only |
| Hook on merge only | Only merges made by `gh pr merge` in a hooked client | None; the session announces | Tool refuses | Session does both | In the session |
| Host poller only | Yes | Yes, unless ambient stacks are excluded, which then never deploy | Tool refuses | Can claim; cannot send a heads-up | Needs its own channel |
| Manifest + tool | Not a trigger by itself | — | — | — | — |

No single trigger is enough. The rule-only option is what exists today. A poller alone either
restarts mcpx under every session without warning or leaves the ambient stacks, most of the
ones that matter, undeployed. A hook alone misses merges made outside a session. The
manifest and tool are needed under every option and carry all of the safety logic, so the
triggers stay thin.

## Limits

- Changes that are not in git (`.env` files, `secrets/`, certificates) are not deployed;
  restart the stack by hand after changing one.
- Stacks are never started or removed. A new stack, or one moved to another directory,
  needs a manifest entry and a manual first start. `status` lists changed files no stack
  owns.
- monarch-money runs from `ai-private`, not this repository, and is not covered.
- `resource_room.py` is found under `~/.claude/plugins/cache` (newest copy); set
  `LIVE_DEPLOY_ROOM_SCRIPT` to pin one.
