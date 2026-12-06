# Graphify Workspace + Per-Repo Setup

> Implementation guide for a **dual-mode graphify deployment** — one workspace graph spanning a coupled cluster of repos, plus per-repo graphs for everything else.
>
> Companion to [code-intelligence-for-ai-agents.md](./code-intelligence-for-ai-agents.md) (which surveys the problem space and design alternatives). This doc is the **how**, that one is the **why**.
>
> Last updated: 2026-12-03

---

## TL;DR

```
┌─────────────────────────┐         ┌─────────────────────────┐
│  Coupled repo cluster   │ ───────▶│   workspace graph       │
│  (e.g. work product)    │  hooks  │   (cross-repo edges)    │
└─────────────────────────┘         └─────────────────────────┘

┌─────────────────────────┐         ┌─────────────────────────┐
│  Standalone repos       │ ───────▶│   per-repo graphs       │
│  (e.g. personal tools)  │  hooks  │   (isolated, simple)    │
└─────────────────────────┘         └─────────────────────────┘
```

Use the **workspace pattern** when you need cross-repo queries like *"what calls `Foo.Bar` across services?"* Use **per-repo** when the repo is mostly independent and you just want fast in-repo navigation.

---

## When to use which pattern

| Pattern | Best for | Trade-offs |
|---|---|---|
| **Workspace graph** | Multi-repo product where services call each other (HTTP, NuGet refs, shared libs) | One large graph; rebuild on any-repo commit; cross-repo edges preserved |
| **Per-repo graph** | Independent tools / utilities / personal projects | Smaller graphs; fast rebuilds; no cross-repo navigation |

You can run **both** on one machine. The two modes don't interfere — they live in different `graphify-out/` directories.

---

## Architecture

![Architecture diagram](./graphify-workspace-setup-architecture.svg)

```plantuml
@startuml
!theme plain
skinparam backgroundColor #FEFEFE
skinparam roundCorner 8
skinparam defaultFontName "Segoe UI"
skinparam defaultFontSize 11
skinparam shadowing false
skinparam linetype ortho
skinparam nodesep 18
skinparam ranksep 28
skinparam packageStyle frame

' --- 3 semantic colors: work (blue), solo (green), config (purple) ---
skinparam rectangle {
  BackgroundColor<<work>>    #BBDEFB
  BorderColor<<work>>        #1565C0
  FontColor<<work>>          #0D47A1
  BackgroundColor<<solo>>    #C8E6C9
  BorderColor<<solo>>        #2E7D32
  FontColor<<solo>>          #1B5E20
  BackgroundColor<<cfg>>     #E1BEE7
  BorderColor<<cfg>>         #6A1B9A
  FontColor<<cfg>>           #4A148C
  BackgroundColor<<agent>>   #ECEFF1
  BorderColor<<agent>>       #455A64
  FontColor<<agent>>         #263238
}

skinparam package {
  BackgroundColor<<headerCfg>>  #F3E5F5
  BorderColor<<headerCfg>>      #8E24AA
  BackgroundColor<<colWork>>    #F5FAFF
  BorderColor<<colWork>>        #1565C0
  BackgroundColor<<colSolo>>    #F5FBF5
  BorderColor<<colSolo>>        #2E7D32
}

' === TOP: shared config (single source of truth) ===
package "Config — ~/ai/local.yaml + .graphifyignore" <<headerCfg>> {
  rectangle "**scan_root**\nwhere graphify walks" <<cfg>> as cfg_scan
  rectangle "**output_dir**\nwhere graph.json lives" <<cfg>> as cfg_out
  rectangle "**.graphifyignore**\nat scan_root\nallowlist of coupled repos" <<cfg>> as cfg_ignore
  cfg_scan -[hidden]right- cfg_out
  cfg_out  -[hidden]right- cfg_ignore
}

' === LEFT COLUMN: workspace pattern (coupled cluster) ===
package "Workspace pattern — coupled cluster" <<colWork>> {
  rectangle "**Coupled repos**\nA, B, C ... in scan_root" <<work>> as src_w
  rectangle "**Workspace hook**\ngraphify-workspace-hook.sh\n(custom, reads scan_root)" <<work>> as hook_w
  rectangle "**Workspace graph**\noutput_dir/graph.json\ncross-repo edges preserved" <<work>> as art_w
  src_w  -[#1565C0,thickness=2]down-> hook_w : on commit
  hook_w -[#1565C0,thickness=2]down-> art_w  : rebuild (AST)
}

' === RIGHT COLUMN: per-repo pattern (standalone) ===
package "Per-repo pattern — standalone repos" <<colSolo>> {
  rectangle "**Standalone repo**\nX (independent)" <<solo>> as src_s
  rectangle "**Default hook**\ngraphify hook install\n(per-repo)" <<solo>> as hook_s
  rectangle "**Per-repo graph**\n<repo>/graphify-out/graph.json\nisolated, no cross-repo edges" <<solo>> as art_s
  src_s  -[#2E7D32,thickness=2]down-> hook_s : on commit
  hook_s -[#2E7D32,thickness=2]down-> art_s  : rebuild (AST)
}

' === BOTTOM: shared consumer ===
rectangle "**AI agents** — Claude Code, Cursor, Copilot\n/graphify query · /graphify path · /graphify explain" <<agent>> as agents

' --- config drives both patterns ---
cfg_scan   -[#6A1B9A,dashed]down-> src_w   : "filters via\n.graphifyignore"
cfg_out    -[#6A1B9A,dashed]down-> art_w   : "routes via\njunction"

' --- both patterns serve the agent layer ---
art_w -[#455A64]down-> agents
art_s -[#455A64]down-> agents

legend bottom right
  |<#BBDEFB> **Workspace** — coupled cluster (one shared graph) |
  |<#C8E6C9> **Per-repo** — standalone (one graph per repo) |
  |<#E1BEE7> **Config** — single source of truth for both patterns |
  | Hooks run AST-only — no LLM key needed at runtime |
endlegend

@enduml
```

---

## Setup — generic steps

### Step 0 — Prerequisites

```bash
# Install graphify (CLI + Python package)
uv tool install graphifyy
# OR: pipx install graphifyy

# Register as a Claude Code skill (creates ~/.claude/skills/graphify/)
graphify install
```

You do **not** need an LLM API key for AST-only operation, but the bare `graphify <path>` CLI invocation will demand one. The hooks and the build script below bypass this by calling graphify's internals directly.

### Step 1 — Decide your scope split

Two questions:

1. **Which repos talk to each other?** Group those — they become your *coupled cluster*. Example: a microservice product where services share NuGet packages or call each other over HTTP.
2. **Which repos are standalone?** Each gets its own per-repo graph.

Leave worktrees out of the allowlist you write. A generated block adds each repo's most recently active worktree (see [Worktrees](#worktrees)).

### Step 2 — Set up the coupled cluster (workspace pattern)

#### a. Pick a parent directory for the coupled repos

Doesn't have to contain ONLY those repos. The `.graphifyignore` allowlist filters in just the ones you want.

Example: all your repos already live under `~/code/`. That's your `scan_root`.

#### b. Create `.graphifyignore` at `scan_root`

```gitignore
# Deny every top-level folder by default (keep the leading slash)
/*/

# Re-include the coupled cluster (one entry per repo, must end in /)
!service-a/
!service-b/
!shared-libs/
!gateway/

# Skip noise inside the allowed dirs
**/.git/
**/node_modules/
**/bin/
**/obj/
**/dist/
**/build/
```

The deny-then-allowlist pattern keeps the ignore file stable as you add new repos to the parent dir — new ones are excluded by default; only explicit additions to the allowlist join the workspace.

Anchor the deny rule to `scan_root` with the leading slash. graphify, like git, matches a pattern whose only slash is the trailing one (`*/`), or that has none (`*`), against each entry's own name at every depth. Unanchored, the rule would also deny every folder inside the re-included repos, and `!service-a/` would bring back only that repo's top folder, so the graph would lose everything below it.

#### c. Pick a separate `output_dir` (recommended)

Keep graph artifacts OUT of your source-code tree. Example: `~/workspace/graphs/myproduct/graphify-out/`. The hook script will route writes there via a junction.

#### d. Configure `~/ai/local.yaml`

```yaml
graphify:
  scan_root:  /path/to/coupled/repos          # parent dir containing the cluster
  output_dir: /path/to/workspace/graphify-out  # where graph.json lives
```

#### e. Create the junction (Windows) or symlink (macOS/Linux)

The hook script writes graph output to `scan_root/graphify-out/`. To redirect those writes to `output_dir`, create a directory link:

**Windows (no admin needed, uses junction):**
```bash
# Via PowerShell from Git Bash
powershell.exe -NoProfile -Command "cmd /c mklink /J <scan_root>\graphify-out <output_dir>"
```

**macOS/Linux:**
```bash
ln -s <output_dir> <scan_root>/graphify-out
```

Verify:
```bash
ls -la <scan_root>/graphify-out      # should show -> <output_dir>
```

#### f. Install the workspace hook in each coupled repo

Install the hook scripts with `sh scripts/graphify/install.sh` (see [The scripts](#the-scripts)), then point each coupled repo at the shared dispatcher:

```bash
git -C <repo> config core.hooksPath ~/.local/bin/githooks
```

Nothing is written into the repo. Worktrees share their repo's config, so they are covered too. A Husky repo keeps its own hooks: the dispatcher runs `<repo>/.husky/<event>` after the graphify hook, skipping any `.husky` file that is itself an old graphify hook copy.

#### g. Initial build

The hooks only update an existing graph, and launch nothing until `<scan_root>/graphify-out/graph.json` exists. (They test the file, not the folder, because `graphify-out` may be a junction that always exists. A hook rebuild with no graph would write a graph of just the files a commit touched, while graphify records the whole scan in its manifest, and a later `graphify update` would then find nothing to do.) Build the first one with graphify's own update command. It runs the same AST-only rebuild the hooks use, needs no LLM key, and builds everything when there is no graph yet:

```bash
graphify update <scan_root>
```

Commits made while it runs are not lost: the hooks append their paths to `graphify-out/.pending_changes`, and `graphify update` drains that queue when it has built the graph.

Later full rebuilds go through the hook path instead, so they queue behind hook rebuilds (see [Rebuild locking](#rebuild-locking)).

Result: full `graph.json` + `GRAPH_REPORT.md` at `<output_dir>/`.

### Step 3 — Set up each standalone repo (per-repo pattern)

For each standalone repo, just install graphify's default hooks:

```bash
cd <repo>
graphify hook install
```

That installs post-commit + post-checkout hooks targeting `<repo>/graphify-out/`. Each commit rebuilds the per-repo graph in place.

Initial build (AST-only, no LLM key):
```bash
graphify update <repo>
```

Add `graphify-out/` to the repo's `.gitignore` so graph artifacts don't get tracked.

---

## The scripts

### Hook scripts (workspace pattern)

The source is [`scripts/graphify/`](../scripts/graphify/) in this repo. Edit the scripts there and install them. The copies in `~/.local/bin/` are install output, and the next install overwrites any edit made to them.

| File | Role |
|---|---|
| `bin/githooks/graphify-hook-dispatch.source` | Shared dispatcher. Installed to `~/.local/bin/githooks/` under each event name it serves; repos opt in by pointing `core.hooksPath` there. It runs the graphify hook for the event, then the repo's `<common-git-dir>/hooks/<event>.d/*`, then its `.husky/<event>`. |
| `bin/graphify-workspace-hook.sh` | post-commit and post-checkout |
| `bin/graphify-post-merge-hook.sh` | post-merge (catches `git pull`; diffs `ORIG_HEAD..HEAD`, so a multi-commit pull is not cut to its last commit) |
| `bin/graphify-post-rewrite-hook.sh` | post-rewrite (rebase, `commit --amend`) |
| `bin/graphify-hook-lib.sh` | Shared POSIX-sh library: scan-root lookup, which checkout feeds which workspace path, the rebuild lock, the detached launch |
| `bin/graphify-worktree-list.py` | Regenerates the managed worktree block of the workspace `.graphifyignore` (see [Worktrees](#worktrees)) |
| `bin/graphify-workspace-rebuild.py` | The rebuild itself, run under the lock; calls graphify's internal `_rebuild_code` |
| `workspace.graphifyignore` | The workspace allowlist. Install renders it to `<scan_root>/.graphifyignore`, with the managed block generated for the machine |
| `install.sh` | Copies the above into place |
| `tests/` | `test-hooks.sh` (real git operations against scratch repos) and `test_worktree_list.py` |

Install, after a dry run that prints every file it would change and the allowlist diff:

```bash
sh scripts/graphify/install.sh --dry-run
sh scripts/graphify/install.sh
```

Each replaced file is first copied to `~/.cache/graphify-install-backup/<time>/`. `--bin DIR` installs somewhere other than `~/.local/bin`, `--scan-root DIR` renders another workspace's allowlist, and `--no-ignore` leaves the allowlist alone. Files are copied rather than linked because Windows symlinks need admin rights or Developer Mode.

Key behaviors:

- Changed paths are keyed by the directory the change happened in: `platform/...` for the canonical clone, `platform-my-feature/...` for a worktree. A checkout is indexed only when `.graphifyignore` re-includes its directory; anything else launches nothing.
- Reads `scan_root` from `~/ai/local.yaml` via `yq` (fallback `/c/Repositories`).
- Skips during rebase, merge and cherry-pick; honours `GRAPHIFY_SKIP_HOOK=1`.
- Detects the uv-installed graphifyy Python.
- Rebuilds run detached, so `git commit` returns at once. Output goes to `~/.cache/graphify-workspace-rebuild.log`.

### Rebuild locking

Each hook launches a detached shell that:

1. Regenerates the worktree list (outside the lock; the write is atomic and idempotent).
2. Takes the workspace mutex: an atomic `mkdir` of `graphify-out/.rebuild.lock.d` holding `pid` and a `ts` heartbeat refreshed every 30 s. A holder that has died, or stayed silent for `GRAPHIFY_LOCK_TTL` (3600 s), is taken over. Because renames act on the lock's name, a contender owns the lock only once its exclusively created `pid` reads back as its own. A takeover checks the pid right before and right after renaming the stale lock away, and puts back a live lock it caught by mistake.
3. Waits up to `GRAPHIFY_LOCK_WAIT` (120 s). If the lock stays busy it appends its paths to `graphify-out/.pending_changes` (and touches `.pending_incremental` when an incremental pass is pending) and exits. A launch with no paths, made only for a pending incremental pass, does not wait: it touches `.pending_incremental` at once.
4. Runs `graphify-workspace-rebuild.py`, which calls `_rebuild_code`. graphify takes its own lock (`graphify-out/.rebuild.lock`), merges `.pending_changes` into the pass, and afterwards drains anything queued meanwhile, up to 20 more passes.
5. If a rebuild with paths fails, graphify has already drained them. The script appends its own paths to `.pending_changes` again and writes `graphify-out/.worktree_list_changed`, so the next launch, even one with no paths, runs an incremental pass. That pass also finds paths that other requests queued, because a failed rebuild does not update graphify's manifest. An incremental pass that fails keeps the marker until one succeeds.

So concurrent commits are combined, never run in parallel, and never dropped. A failed rebuild is redone by the next launch.

The paths reach the detached shell and Python through the environment, and a process whose environment is too large does not start (about 1.5 MB of paths failed on Windows). A change set over 256 KB (`GRAPHIFY_CHANGED_MAX_BYTES`), from a large merge or rebase, is therefore appended to `.pending_changes` and run as an incremental pass instead.

To run a manual rebuild through the same path, so it waits for a running hook rebuild instead of racing it:

```bash
GRAPHIFY_REBUILD_MODE=full GRAPHIFY_LOCK_WAIT=14400 sh -c '. ~/.local/bin/graphify-hook-lib.sh && graphify_launch_rebuild "" "$(graphify_resolve_scan_root)"'
```

Keep the long `GRAPHIFY_LOCK_WAIT`: a full request has no paths to queue, so if it gives up waiting it is dropped, with only a "lock busy" line in the log.

`GRAPHIFY_REBUILD_MODE=incremental` re-extracts only what differs from graphify's manifest. Progress is in the rebuild log; the run is over when `graphify-out/.rebuild.lock.d` is gone.

To stop hook rebuilds, set `GRAPHIFY_SKIP_HOOK=1` in the environment git runs in. It works per process, so it has to be set before an editor or agent session starts. To stop them everywhere at once, unset `core.hooksPath` in the repos (this also stops the Husky passthrough).

### Worktrees

Worktrees are flat siblings of their clone (`platform-my-feature/` next to `platform/`), so the hand-written allowlist does not match them. A generated block at the end of `.graphifyignore`, between the `BEGIN managed worktrees` and `END managed worktrees` markers, re-includes **one worktree per canonical repo**: its most recently active one. Branch work is then extracted in the same pass as the canonical clones, so an agent in a listed worktree sees its own branch, and edges form between in-progress branches in different repos.

`graphify-worktree-list.py` writes the block. For each canonical repo the allowlist re-includes, it considers the repo's linked worktrees (from `git worktree list`) and picks the most recently active one that:

- sits directly under the scan root. A `!name/` re-include can only name a top-level directory, so worktrees nested in a repo (`matching/.claude/worktrees/...`) or in a container folder (`aspire-latest/platform`) never qualify.
- is on a branch. Detached worktrees hold review checkouts, test fleets and mid-rebase states, and fleets are created in batches that would all look equally fresh.
- still exists, and was active in the last 14 days (`--max-age-days`, or `GRAPHIFY_WORKTREE_MAX_AGE_DAYS`).

The worktree the block lists now keeps its place, while it is still eligible, until a rival was active more than 60 minutes after it (`--switch-margin-min`, or `GRAPHIFY_WORKTREE_SWITCH_MARGIN_MIN`). Without that margin, two sessions working in two worktrees of one repo would swap the entry, and force an incremental rebuild, on every commit. A listed worktree that stops being eligible is replaced at once.

Activity is the time of the last entry in the worktree's HEAD reflog, which every commit, checkout, reset, merge and rebase appends to. File modification times are no use here: `git gc` rewrites the reflogs of every worktree of a repo at once, a commit never touches the worktree's `HEAD` file, and `git status` touches the index of any worktree an editor has open.

When it runs:

- At the start of every hook-launched rebuild. git has no hook for `git worktree remove`, so this is also where removed worktrees drop out.
- On `git worktree add`, from post-checkout.
- On a commit, checkout, merge or rewrite in a worktree that is on a branch but not listed; that activity may make it its repo's most recent worktree. This includes events that change no files, such as `git checkout -b`, an empty commit, or `git switch -c` in a detached worktree. Its files are indexed only once the block lists it.

When the block changes, the script first writes `graphify-out/.worktree_list_changed`. The next rebuild sees it and runs graphify's incremental mode, which extracts a newly listed worktree in full and evicts a dropped one. An ordinary hook rebuild re-extracts only the files a commit touched, which would never bring in the rest of a new worktree.

The hooks write the same marker when a listed directory is checked out anew: a listed worktree removed and added again at the same path on another branch leaves the block unchanged, but the graph still holds the old branch's files. The rebuild script writes it too, after a failed rebuild (see Rebuild locking).

To see what it would write, and why, without changing anything:

```bash
python ~/.local/bin/graphify-worktree-list.py --explain
```

`--write` rewrites the block, and does nothing when the result is unchanged. Edit the rest of the allowlist in `scripts/graphify/workspace.graphifyignore` and install it; do not hand-edit the block.

### After a graphify upgrade

graphify has no public rebuild API, so `bin/graphify-workspace-rebuild.py` calls two private functions in `graphify.watch`: `_rebuild_code` (with the `changed_paths`, `incremental` and `force` keywords) and `_apply_resource_limits`. Only `engine_has_incremental` and `engine_rebuild`, at the top of that file, touch them. After upgrading graphify, check that they still exist in the installed copy:

```bash
"$(. ~/.local/bin/graphify-hook-lib.sh && graphify_detect_python)" -c \
  "import inspect, graphify.watch as w; print(inspect.signature(w._rebuild_code)); w._apply_resource_limits"
```

If one was renamed or re-signed, adapt those two functions and reinstall. `tests/test-hooks.sh` runs against a stub with the same signature, so it cannot detect such a change.

Then check that graphify's own rebuild lock still excludes a second holder. Hook rebuilds do not rely on it, since they hold the mutex described under Rebuild locking, but a `graphify update` run by hand does not take that mutex, and graphify's lock is all that keeps it from racing a hook rebuild:

```bash
"$(. ~/.local/bin/graphify-hook-lib.sh && graphify_detect_python)" -c "
import pathlib, tempfile, graphify.watch as w
with tempfile.TemporaryDirectory() as d:
    with w._rebuild_lock(pathlib.Path(d)) as a, w._rebuild_lock(pathlib.Path(d)) as b:
        print('graphify lock works' if a and not b else 'NO LOCK: a graphify update can race the hooks')
"
```

If it prints `NO LOCK`, or `_rebuild_lock` is gone, stop running `graphify update` by hand while hooks may fire; use the manual one-liner under Rebuild locking, which takes the mutex.

---

## Data flow on commit

![Data flow on commit](./graphify-workspace-setup-flow.svg)

```plantuml
@startuml
!theme plain
skinparam backgroundColor #FEFEFE
skinparam defaultFontName "Segoe UI"
skinparam defaultFontSize 11

actor "You" as user

participant "git commit" as git
participant "post-commit hook" as hook
participant "yq" as yq
participant "local.yaml" as cfg
database "background\nrebuild" as bg
database "graph.json\n(via junction)" as graph

user -> git: commit changes
activate git
git -> hook: fires
activate hook
hook -> yq: read graphify.scan_root
yq -> cfg: query
cfg --> yq: scan_root path
yq --> hook: path
hook -> hook: prefix changed paths\nwith repo name
hook -> bg: nohup detached invocation
deactivate hook
git --> user: commit returns immediately
deactivate git
bg -> bg: chdir(scan_root)
bg -> bg: _rebuild_code(\n  ".",\n  changed_paths=workspace_paths\n)
bg -> graph: write incrementally
note right of graph
  Junction:
  scan_root/graphify-out
    → output_dir/graphify-out
  So writes land at output_dir.
end note
@enduml
```

---

## Trade-offs and gotchas

**LLM key.** Graphify's CLI invocation (`graphify <path>`) demands an LLM key even for AST-only operation. The hooks and the build script bypass this by calling internals (`_rebuild_code`, `graphify.extract.extract`) directly. If you skip the workaround scripts and run the CLI, set `GEMINI_API_KEY` (cheapest) or `ANTHROPIC_API_KEY`.

**Windows symlinks vs junctions.** Symbolic links on Windows require admin OR Developer Mode. Junctions don't (since 2008). Junctions only work same-volume, directory only — sufficient for the `scan_root/graphify-out → output_dir` redirect.

**Cross-repo edges in workspace mode.** Graphify's structural extraction across multiple repos under one scan_root produces cross-repo edges where appropriate (shared symbol references, etc.). This is the entire point of the workspace pattern.

**Per-repo hook + workspace hook in same repo = double rebuild.** If a repo is in BOTH a coupled cluster and you accidentally run `graphify hook install`, you'd have two competing hooks. Audit `.git/hooks/post-commit` before installing.

**Worktree inheritance.** Worktrees share their repo's config, so a repo-level `core.hooksPath` covers all of them. A worktree's commits reach the graph only while the managed block lists it. `.husky/` is in the working tree, so a Husky repo's worktrees run whatever their own checkout holds.

**Polluting the source tree.** The default graphify behavior writes `graphify-out/` inside the directory it scans. For workspace mode at a generic `scan_root`, that means graph artifacts land alongside your source code. The junction trick documented here is the workaround — point a stable name at a separate location.

---

## Cross-references

- **Why this pattern exists** (problem space + alternatives): [code-intelligence-for-ai-agents.md](./code-intelligence-for-ai-agents.md)
- **Graphify upstream**: https://github.com/safishamsi/graphify
- **Companion qdrant RAG setup**: [../mcps/qdrant-mcp/README.md](../mcps/qdrant-mcp/README.md) — complementary semantic-search layer
