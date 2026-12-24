# Qdrant RAG MCP Server

Semantic search over Obsidian vault content and Git repositories via Qdrant vector database, exposed as MCP tools through mcp-proxy SSE endpoints, fronted by the mcpx gateway.

## Architecture

The system has two flows that meet only at the Qdrant collections, so they are drawn
separately: the **request path** (synchronous, read, fan-in through the gateway chain)
and the **indexing path** (asynchronous, write, three fully independent pipelines).
Combining them puts the collections in the middle with edges arriving from both
directions — which is what made the previous single diagram unreadable.

### Request path (query time)

```plantuml
@startuml qdrant-request-path
!theme plain
skinparam backgroundColor white
skinparam roundCorner 8
skinparam defaultFontName "Segoe UI"
skinparam defaultFontSize 11
skinparam shadowing false
skinparam packageStyle frame
skinparam nodesep 22
skinparam ranksep 42
hide stereotype

title Qdrant RAG — Request Path (query time)\n<size:10>verified against live system 2026-08-18</size>

skinparam package {
  BackgroundColor<<clients>> #ECEFF1
  BorderColor<<clients>> #546E7A
  BackgroundColor<<gw>> #E8F5E9
  BorderColor<<gw>> #2E7D32
  BackgroundColor<<mcp>> #F3E5F5
  BorderColor<<mcp>> #8E24AA
  BackgroundColor<<db>> #EDE7F6
  BorderColor<<db>> #5E35B1
}

skinparam rectangle {
  BackgroundColor<<client>> #CFD8DC
  BorderColor<<client>> #455A64
  BackgroundColor<<gwbox>> #A5D6A7
  BorderColor<<gwbox>> #2E7D32
  BackgroundColor<<work>> #BBDEFB
  BorderColor<<work>> #1565C0
  BackgroundColor<<public>> #C8E6C9
  BorderColor<<public>> #2E7D32
  BackgroundColor<<notes>> #FFE0B2
  BorderColor<<notes>> #E65100
  BackgroundColor<<empty>> #FFCDD2
  BorderColor<<empty>> #C62828
}

skinparam database {
  BackgroundColor<<work>> #BBDEFB
  BorderColor<<work>> #1565C0
  BackgroundColor<<public>> #C8E6C9
  BorderColor<<public>> #2E7D32
  BackgroundColor<<notes>> #FFE0B2
  BorderColor<<notes>> #E65100
  BackgroundColor<<empty>> #FFCDD2
  BorderColor<<empty>> #C62828
}

rectangle "**AI clients**\nClaude Code · VS Code Copilot · Claude Desktop\nOpenCode · Cline / Kilo Code" <<client>> as clients

package "mcpx gateway — added 2026-06-16" <<gw>> {
  rectangle "**mcpx**\n:9000 MCP  ·  :5173 control plane\ntool groups + per-consumer RBAC" <<gwbox>> as mcpx
}

package "qdrant-mcp container  :7020  (mcp-proxy)" <<mcp>> {
  rectangle "**qdrant-code-work**\n""/servers/qdrant-code-work/sse""" <<work>> as s_cw
  rectangle "**qdrant-code-public**\n""/servers/qdrant-code-public/sse""" <<public>> as s_cp
  rectangle "**qdrant-notes-work**\n""/servers/qdrant-notes-work/sse""" <<notes>> as s_nw
  rectangle "**qdrant-notes-personal**\n""/servers/qdrant-notes-personal/sse""" <<notes>> as s_pe
  s_cw -[hidden]right- s_cp
  s_cp -[hidden]right- s_nw
  s_nw -[hidden]right- s_pe
}

package "qdrant — vector DB  :6333 HTTP  ·  :6334 gRPC" <<db>> {
  database """code-work__jina""\njina-v2-base-code · 768d\n~191k pts" <<work>> as c_cw
  database """code-public__jina""\njina-v2-base-code · 768d\n~14.6k pts" <<public>> as c_cp
  database """notes-work""\nall-MiniLM-L6-v2 · 384d\n~5.1k pts" <<notes>> as c_nw
  database """notes-personal""\nall-MiniLM-L6-v2 · 384d\nall other vault notes" <<notes>> as c_pe
  c_cw -[hidden]right- c_cp
  c_cp -[hidden]right- c_nw
  c_nw -[hidden]right- c_pe
}

clients --> mcpx : MCP  ·  tool name\n""mcp__mcpx__<server>__qdrant-find""
mcpx --> s_cw : SSE
mcpx --> s_cp : SSE
mcpx --> s_nw : SSE
mcpx --> s_pe : SSE

s_cw --> c_cw
s_cp --> c_cp
s_nw --> c_nw
s_pe --> c_pe

legend bottom left
  <back:#BBDEFB>     </back>  work scope (Work repos / notes)
  <back:#C8E6C9>     </back>  public + personal repos
  <back:#FFE0B2>     </back>  Obsidian notes
  <size:10>All four named servers come from ONE ""servers.json"" — that is how mcp-proxy works,</size>
  <size:10>not four merged services. Recovery order: qdrant → qdrant-mcp → mcpx last (clears stale SSE).</size>
endlegend

@enduml
```

### Indexing path (background, write time)

```plantuml
@startuml qdrant-indexing-path
!theme plain
skinparam backgroundColor white
skinparam roundCorner 8
skinparam defaultFontName "Segoe UI"
skinparam defaultFontSize 11
skinparam shadowing false
skinparam packageStyle frame
skinparam nodesep 24
skinparam ranksep 38
hide stereotype

title Qdrant RAG — Indexing Path (background, write time)\n<size:10>three independent watcher containers</size>

skinparam rectangle {
  BackgroundColor<<src>> #ECEFF1
  BorderColor<<src>> #546E7A
  BackgroundColor<<work>> #BBDEFB
  BorderColor<<work>> #1565C0
  BackgroundColor<<public>> #C8E6C9
  BorderColor<<public>> #2E7D32
  BackgroundColor<<notes>> #FFE0B2
  BorderColor<<notes>> #E65100
  BackgroundColor<<drop>> #FFCDD2
  BorderColor<<drop>> #C62828
}

skinparam database {
  BackgroundColor<<work>> #BBDEFB
  BorderColor<<work>> #1565C0
  BackgroundColor<<public>> #C8E6C9
  BorderColor<<public>> #2E7D32
  BackgroundColor<<notes>> #FFE0B2
  BorderColor<<notes>> #E65100
  BackgroundColor<<empty>> #FFCDD2
  BorderColor<<empty>> #C62828
}

' ── sources ──────────────────────────────────────────────
rectangle "<b>C:\\Repositories</b>\nmounted ""/repos"" (read-only)" <<src>> as src_repos
rectangle "<b>Obsidian vault</b>\nmounted ""/vault""" <<src>> as src_vault

' ── watchers ─────────────────────────────────────────────
rectangle "<b>repo-watcher-work</b>\nimage per ""INDEXER_ACCEL""\nyaml ""watcher-repos.yaml""\nlock ""/app/.watcher-repos.lock""" <<work>> as w_work
rectangle "<b>repo-watcher-public</b>\nimage per ""INDEXER_ACCEL""\nyaml ""watcher-repos-public.yaml""\nlock ""/app/.watcher-repos-public.lock""" <<public>> as w_pub
rectangle "<b>obsidian-watcher</b>\n""qdrant-mcp-indexer:cpu""\nyaml ""watcher-obsidian.yaml""\nlock ""/app/.watcher.lock""" <<notes>> as w_obs

' ── indexers ─────────────────────────────────────────────
rectangle "<b>index_repos.py</b>\n--config ""repos-work.yaml""\njina-v2-base-code · 768d" <<work>> as i_work
rectangle "<b>index_repos.py</b>\n--config ""repos-public.yaml""\njina-v2-base-code · 768d" <<public>> as i_pub
rectangle "<b>index_obsidian.py</b>\n--config ""indexer.yaml""\nall-MiniLM-L6-v2 · 384d" <<notes>> as i_obs

' ── routing gate (the non-obvious part) ──────────────────
rectangle "<b>routing rules</b>\n“0 Work” → notes-work\nall other eligible notes → notes-personal" <<notes>> as gate

' ── collections ──────────────────────────────────────────
database """code-work__jina""\n~191k pts" <<work>> as c_cw
database """code-public__jina""\n~14.6k pts" <<public>> as c_cp
database """notes-work""\n502 files · ~5.1k pts" <<notes>> as c_nw
database """notes-personal""\nall other vault notes" <<notes>> as c_pe

' ── lane wiring (parallel, no crossings) ─────────────────
src_repos --> w_work
src_repos --> w_pub
src_vault --> w_obs

w_work --> i_work : subprocess
w_pub  --> i_pub  : subprocess
w_obs  --> i_obs  : subprocess

i_work --> c_cw
i_pub  --> c_cp
i_obs  --> gate
gate   --> c_nw : matches
gate   --> c_pe : default

' ── layout anchors ───────────────────────────────────────
src_repos -[hidden]right- src_vault
w_work -[hidden]right- w_pub
w_pub  -[hidden]right- w_obs
c_cw -[hidden]right- c_cp

note left of w_work
  <b>Why one lane can freeze alone</b>
  Both repo watchers run the <b>same image</b> and
  watch the <b>same mount</b>. They differ only by
  which yaml is bind-mounted to ""/app/watcher.yaml"".
  Each lock lives in its <b>own</b> container writable
  layer — which is why ""work"" froze for 35 days
  while ""public"" kept indexing normally.
end note

legend bottom left
  <back:#BBDEFB>     </back>  work scope (Work)
  <back:#C8E6C9>     </back>  public + personal repos
  <back:#FFE0B2>     </back>  Obsidian notes
  <size:10>Cadence — repo watchers: poll 30s · debounce 300s · min interval 600s</size>
  <size:10>Cadence — obsidian-watcher: poll 2s · debounce 30s · min interval 60s</size>
endlegend

@enduml
```

## Components

### Qdrant DB

Vector database running in Docker.

```bash
docker run -d --name qdrant \
  -p 6333:6333 -p 6334:6334 \
  -v ~/qdrant_storage:/qdrant/storage \
  qdrant/qdrant
```

### qdrant-mcp Container

Standalone Debian-based container (`python:3.12-slim`) running `mcp-proxy` + `mcp-server-qdrant`. Debian is required because `onnxruntime` (dependency of `fastembed`) has no wheels for Alpine Linux on ARM.

- **Port:** 7020
- **Embedding model:** set **per named server**, not globally — code collections use `jinaai/jina-embeddings-v2-base-code` (768d), notes collections use `sentence-transformers/all-MiniLM-L6-v2` (384d). See the table below.
- **Vector name:** derived from the model by mcp-server-qdrant's FastEmbed provider — `fast-jina-embeddings-v2-base-code` or `fast-all-minilm-l6-v2`.
- **Named servers:** Configured in `servers.json` — one entry per Qdrant collection. The container exposes each as an SSE endpoint at `/servers/<name>/sse`.

> **One container, many servers.** mcp-proxy hosts *N* MCP servers from a single
> `servers.json`, each on its own SSE path. Four collections served by one container is
> how mcp-proxy is designed to work — it is not four services that were merged.

#### Collections

| Named server | Collection | Content | Embedding model | Dims | Points |
|---|---|---|---|---|---|
| `qdrant-code-work` | `code-work__jina` | Work canonical repos | `jina-embeddings-v2-base-code` | 768 | ~191k |
| `qdrant-code-public` | `code-public__jina` | bobthearsonist personal repos | `jina-embeddings-v2-base-code` | 768 | ~14.6k |
| `qdrant-notes-work` | `notes-work` | Obsidian vault, **only** `0 Work` | `all-MiniLM-L6-v2` | 384 | machine-specific |
| `qdrant-notes-personal` | `notes-personal` | Remaining eligible Obsidian vault notes on home machines | `all-MiniLM-L6-v2` | 384 | machine-specific |

> **Removed 2026-08-18:** the bare `code-work` and `code-public` collections (MiniLM 384d,
> ~757k points, 1.9 GB) were deleted after the migration to the Jina code model left them
> orphaned. Qdrant storage went 2.9 GB → 1017 MB. Older docs and diagrams that show them
> are stale.

Each collection gets its own entry in `servers.json` (separate SSE endpoint), and is populated by an indexer config (`indexer.yaml` for notes, one `repos-*.yaml` per scope for code).

#### Setup

```bash
# Copy example config and customize for your machine
cp servers.json.example servers.json
# Edit servers.json — declare one entry per collection you want exposed

# Say what this machine embeds on (see Embedding hardware)
echo 'INDEXER_ACCEL=<cpu, nvidia or intel>' >> .env

# Build and start
docker compose up -d --build

# Rebuild after config changes
docker compose up -d --build && docker compose restart
```

### Workshop manual indexer

Location: `indexer/index_manuals.py`

Indexes PDF manuals and markdown notes about one vehicle, listed in `manuals.yaml` (copy
`manuals.yaml.example`). It reads two-column pages a column at a time, splits at the
manual's headings, and stores the page number and engine variant with each chunk. A
scanned PDF without a text layer yields no chunks; run OCR on it first.

Each run rebuilds the collections listed under `targets` from scratch, all from the same
chunks, so models can be compared with the `workshop` corpus in `eval/queries.yaml`:

```bash
export MANUALS_PATH=... NOTES_PATH=... QDRANT_URL=http://127.0.0.1:6333
python index_manuals.py --config manuals.yaml --dry-run    # extract only
python index_manuals.py --config manuals.yaml --recreate   # drop and rebuild
python eval/eval_retrieval.py --queries eval/queries.yaml --corpus workshop
```

### Indexer

Python script that walks the Obsidian vault, chunks markdown files, generates embeddings, and upserts to Qdrant.

Location: `indexer/index_obsidian.py`

#### Setup

```bash
cd indexer

# Copy example config and customize for your machine
cp indexer.yaml.example indexer.yaml
# Edit indexer.yaml:
#   - vault_path comes from ~/ai/local.yaml (machine-specific) — not in this file
#   - Define one or more `collections:` and `routing:` rules to map vault folders to collections
#   - Set skip_unrouted: true to ignore files outside any routing rule (e.g., work-only machine)
```

#### Usage

```bash
# Incremental index (skips unchanged files)
bash indexer/run.sh obsidian

# Re-embed every note
bash indexer/run.sh obsidian --force

# Preview without writing
bash indexer/run.sh obsidian --dry-run
```

#### Configuration (indexer.yaml)

See `indexer.yaml.example` for all options. Key settings:

| Setting | Description |
|---|---|
| `vault_path` + `default_vault` | Root holding every vault, and which vault to index (machine-specific) |
| `collections` | List of Qdrant collections to use |
| `routing` | Maps folder patterns to collections |
| `skip_unrouted` | `true` = skip unmatched files, `false` = use default_collection |
| `skip_dirs` | Folders to ignore entirely |

#### How It Works

1. Reads config from `indexer.yaml` (or command-line `--config`)
2. Walks vault for `.md` files, skipping excluded directories
3. Routes files to collections based on `routing` rules
4. Skips unchanged files (tracked via `.index_state.json` in `INDEXER_STATE_DIR`)
5. Loads the embedding model only once a file actually needs embedding
6. Chunks by markdown headers (H1-H3), falls back to paragraph splitting, max ~800 chars
7. Prepends document title to each chunk for better embedding context
8. Uses `passage_embed` (not `embed` or `query_embed`) to match MCP server behavior
9. Upserts with named vector `fast-all-minilm-l6-v2` and metadata payload
10. Cleans up points for deleted files

Deletion guard: a run that finds no indexable files while the state file lists some
exits non-zero without deleting anything or writing state. If a run would delete more
than half of the indexed files and at least 50, it skips every deletion and keeps their
state entries; pass `--allow-mass-delete` to apply them.

#### Vault scope routing

The home-machine configuration indexes both work and personal notes while preserving
separate search scopes:

```yaml
collections:
  - notes-work
  - notes-personal
routing:
  notes-work:
    - "0 Work"
skip_unrouted: false
default_collection: notes-personal
```

`0 Work` routes to `notes-work`; every other markdown file not excluded by
`skip_dirs` routes to `notes-personal`. Work-only machines should keep
`skip_unrouted: true`, omit `notes-personal`, and index only the explicit work route.

After a route changes, the next run moves the notes it affects: their points leave the old
collection. `--force` is not needed.

## Client Configuration

**Current topology (since 2026-06-16): clients go through the mcpx gateway, not to port 7020 directly.**

```
AI client  ->  mcpx (gateway)  ->  qdrant-mcp (mcp-proxy :7020)  ->  qdrant (:6333 / :6334)
```

mcpx is registered against each named server at
`http://host.docker.internal:7020/servers/{name}/sse` (see `mcps/mcpx/mcp.json`), and
clients then see the tools under the `mcpx` namespace. Configure qdrant on the **gateway**,
not per client.

The direct-to-7020 configurations below are retained for the bypass case only — debugging
qdrant-mcp in isolation, or a client that cannot reach the gateway. Each named server has
its own endpoint at `http://localhost:7020/servers/{name}/sse`; substitute a real server
name (`qdrant-code-work`, `qdrant-code-public`, `qdrant-notes-work`,
`qdrant-notes-personal`).

### VS Code / GitHub Copilot (`mcp.json`) — direct, bypass only

```json
{
  "servers": {
    "qdrant-notes-work": {
      "command": "npx",
      "args": ["--prefer-online", "-y", "mcp-remote", "http://localhost:7020/servers/qdrant-notes-work/sse"]
    },
    "qdrant-code-work": {
      "command": "npx",
      "args": ["--prefer-online", "-y", "mcp-remote", "http://localhost:7020/servers/qdrant-code-work/sse"]
    }
  }
}
```

Config location: `%APPDATA%\Code\User\mcp.json` (Windows) or `~/Library/Application Support/Code/User/mcp.json` (macOS)

### Claude Desktop (`claude_desktop_config.json`)

```json
{
  "mcpServers": {
    "qdrant-notes-work": {
      "command": "npx.cmd",
      "args": ["-y", "mcp-remote", "http://localhost:7020/servers/qdrant-notes-work/sse"]
    }
  }
}
```

Uses `npx.cmd` on Windows (not `npx`). Config location: `%APPDATA%\Claude\claude_desktop_config.json` (Windows) or `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS).

### Claude Code (`settings.local.json`)

Claude Code discovers MCP servers from `~/.claude/.mcp.json` or project-level `.mcp.json`. Enable them in `~/.claude/settings.local.json`:

```json
{
  "enabledMcpjsonServers": ["qdrant-notes-work", "qdrant-code-work"]
}
```

### OpenCode (`opencode.json`)

OpenCode supports SSE natively — no `mcp-remote` bridge needed:

```json
{
  "mcpServers": {
    "qdrant-notes-work": {
      "type": "remote",
      "url": "http://localhost:7020/servers/qdrant-notes-work/sse",
      "enabled": true
    }
  }
}
```

Config location: `.config/opencode/opencode.json` (user-level) or `opencode.json` (project-level).

### Cline / Kilo Code (`mcp_settings.json`)

```json
{
  "mcpServers": {
    "qdrant-notes-work": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://localhost:7020/servers/qdrant-notes-work/sse"]
    }
  }
}
```

Config locations:
- **Cline (VS Code):** `%APPDATA%\Code\User\globalStorage\saoudrizwan.claude-dev\settings\cline_mcp_settings.json`
- **Cline (Standalone):** `~/.cline/data/settings/cline_mcp_settings.json`
- **Kilo Code:** `%APPDATA%\Code\User\globalStorage\kilocode.kilo-code\settings\mcp_settings.json`

### Permissions

Add qdrant tools to auto-approve in `~/ai/permissions/permissions.yaml`. Tool names vary by client — use the `find` and `store` operations for each server.

## MCP Tools

Each named server exposes two operations — 4 servers x 2 = **8 tools total**:

| Operation | Description |
|---|---|
| `qdrant-find` | Semantic search over the collection |
| `qdrant-store` | Store new entries in the collection |

Because clients reach these through mcpx, the gateway name is part of the tool name. What
an agent actually calls today:

```
mcp__mcpx__qdrant-code-work__qdrant-find      mcp__mcpx__qdrant-code-work__qdrant-store
mcp__mcpx__qdrant-code-public__qdrant-find    mcp__mcpx__qdrant-code-public__qdrant-store
mcp__mcpx__qdrant-notes-work__qdrant-find     mcp__mcpx__qdrant-notes-work__qdrant-store
mcp__mcpx__qdrant-notes-personal__qdrant-find mcp__mcpx__qdrant-notes-personal__qdrant-store
```

On a direct (non-gateway) connection the `mcpx` segment is absent and the shape is
client-specific, e.g. `qdrant-code-work_qdrant-find` in Copilot.

## Current State

- **Embedding models:** two in use — `jina-embeddings-v2-base-code` (768d) for the code
  collections, `all-MiniLM-L6-v2` (384d, ~45MB) for notes. Set per named server in
  `servers.json` and per indexer in the yaml configs; the two **must** agree or search
  silently returns garbage.
- **Storage:** ~1017 MB after the 2026-08-18 cleanup (was 2.9 GB).
- Point counts above were read from the live system on 2026-08-18. They vary by machine —
  query Qdrant directly (`curl http://localhost:6333/collections`) for current stats.

### Observability

| What | How |
|---|---|
| mcp-proxy server health | `GET http://localhost:7020/status` → `server_instances` + `api_last_activity` |
| Qdrant collections / points | `GET http://localhost:6333/collections`, or the web UI at `http://localhost:6333/dashboard` |
| Per-server gateway health | `mcpx-mcp-status-1` polls every 30s into its own container logs |

### Recovery order

Start (or restart) in this order — **mcpx last**, so it clears stale SSE sessions against
a backend that is already up:

```
qdrant  ->  qdrant-mcp  ->  mcpx
```

## Repository Indexing

Indexes local Git repositories into one or more code collections for semantic search over codebases.

### Splitting by scope (recommended)

For repositories spanning multiple ownership scopes (e.g., work vs personal), use one config file per scope so queries can target a specific corpus:

| Config (actual) | Collection (actual) | Use case |
|---|---|---|
| `repos-work.yaml` | `code-work__jina` | Employer/team repositories |
| `repos-public.yaml` | `code-public__jina` | Personal / public repositories |

The `__jina` suffix marks the 768d Jina code-embedding generation. The unsuffixed
`code-work` / `code-public` collections were the older 384d MiniLM generation and were
deleted on 2026-08-18.

Each config sets a `qdrant_collection:` field at the top level. The indexer reads this to know where to upsert. Backwards compatible: configs without the field default to a `code` collection (no such collection exists on this machine — both live configs set the field explicitly).

Each config also sets `embedding.model`. **The model in the indexer config and the model in that collection's `servers.json` entry must match** — mismatched models produce vectors of the wrong shape or geometry, and search degrades silently rather than erroring.

A single shared `repos.yaml` is also supported when scope splitting isn't needed.

### Configuration

All repo indexer settings live in `indexer/repos*.yaml` — no code changes needed to add/remove repos or adjust skip patterns.

| Key | Purpose |
|---|---|
| `qdrant_collection` | Destination collection (defaults to `code` for back-compat) |
| `repos_base` | Base directory for repositories (e.g., `~/Repositories`) |
| `repos` | List of repository directory names to index |
| `skip_dirs` | Directories to skip (e.g., `.git`, `node_modules`, `dist`) |
| `skip_files` | Files to skip (e.g., `package-lock.json`, `yarn.lock`) |
| `skip_extensions` | Binary/generated file extensions to skip |
| `index_extensions` | Text file extensions to index |
| `index_filenames` | Specific filenames to always index (e.g., `Dockerfile`, `CLAUDE.md`) |
| `max_chunk_chars` | Maximum chunk size in characters (default: 1200) |
| `respect_gitignore` | Drop files git ignores in repos that are git work trees (default: `true`) |
| `max_file_bytes` | Skip files larger than this; one summary line per repo counts them (default: 1000000) |
| `max_avg_line_chars` | Skip files over 4 KB whose mean line length exceeds this — minified bundles, one-line data blobs (default: 1000; `0` disables) |

The walk is a filesystem walk, so without `respect_gitignore` it would index
gitignored build output and app data sitting inside a repo (a signed-in
browser profile under a gitignored `data/` once made up most of a collection).
With it, each repo is listed with `git ls-files --cached --others
--exclude-standard` and only those paths are walked; `skip_*`/`index_*` still
apply on top. A repo that is not a git work tree, a worktree whose `.git`
points outside the container, or an image without `git` falls back to the plain
walk, and the run logs which mode each repo used. If git fails on a repo that
is a work tree (for example `ls-files` times out), the indexer skips that repo for
the run and leaves its points alone, and the watcher keeps its last listing,
rather than falling back to a walk that would index everything ignored. Nested repositories and
submodules (a stray clone or worktree inside a repo) are skipped, as git does
not list their contents; add them to `repos` to index them. The watcher applies the same listing to its poll walk.

### Chunking Strategy

Code-aware chunking splits by language-specific boundaries:

| Language | Split Pattern |
|---|---|
| Python | `class`, `def`, `async def` |
| TypeScript/JavaScript | `function`, `class`, `const =`, `interface`, `type` |
| Go | `func`, `type` |
| Rust | `fn`, `struct`, `enum`, `impl`, `trait`, `mod` |
| Ruby | `class`, `module`, `def` |
| Shell | Function definitions |
| C#/Java | Class, interface, enum, method declarations |
| Markdown | H1-H3 header boundaries |
| Other text | Paragraph-based fallback, then line-based |

### Usage

```bash
# Incremental index (skips unchanged files)
bash indexer/run.sh repos

# Full re-index
bash indexer/run.sh repos --force

# Preview without writing
bash indexer/run.sh repos --dry-run

# Index the public corpus instead of the work one
REPOS_CONFIG=repos-public.yaml bash indexer/run.sh repos
```

A one-shot run shares its corpus's state with the watcher, so it is incremental too, and
whichever starts second waits for the other to finish. `--force` re-embeds every file and
still removes the points of files that are gone. It
embeds on the hardware this machine sets in [`INDEXER_ACCEL`](#embedding-hardware).

### How It Works

1. Loads configuration from the `--config` yaml (`repos-work.yaml` / `repos-public.yaml`)
2. Walks each repository, respecting `.gitignore` (when it is a git work tree), skip
   patterns, the file-size cap and the minified-file check
3. Skips unchanged files — state is per scope: `.index_repos_state_work.json` /
   `.index_repos_state_public.json` in `INDEXER_STATE_DIR` (the `indexer-state` volume).
   Each entry holds the file's MD5, which decides whether it changed
4. Loads the embedding model only once a file actually needs embedding, so a run in
   which nothing changed never loads CUDA or the model
5. Detects language from file extension for code-aware chunking
6. Prepends `repo/filepath` context to each chunk for better embeddings
7. Uses `passage_embed` with named vector `fast-jina-embeddings-v2-base-code` (768d) —
   **not** the 384d MiniLM vector the notes indexer uses
8. Upserts with deterministic point IDs: `UUID5(repo::filepath::chunk_index)`
9. Cleans up points for deleted files

Deletion guard: a missing `repos_base`, or none of the configured repos existing, exits
non-zero before Qdrant or state is touched. A configured repo whose directory is missing
is skipped and its state entries are kept. If a repo would lose more than half of its
indexed files and at least 50, its deletions are skipped and the entries kept; pass
`--allow-mass-delete` to apply them.

### Tests

They use an in-memory Qdrant and embed nothing, in the CPU image:

```bash
docker run --rm -v "$PWD/indexer:/src:ro" -w /src -e PYTHONDONTWRITEBYTECODE=1 \
  qdrant-mcp-indexer:cpu python -m unittest discover -s tests
```

### Metadata

Each point stores:

```json
{
  "document": "<chunk content>",
  "metadata": {
    "repo": "ai-infrastructure",
    "file_path": "mcps/qdrant-mcp/indexer/index_obsidian.py",
    "language": "python",
    "chunk_index": 0,
    "total_chunks": 5,
    "collection": "code-work__jina",
    "last_modified": "2026-02-27T..."
  }
}
```

### MCP Tools

Exposes the same `qdrant-find` and `qdrant-store` operations as other collections.

## Watcher Sidecars (auto-reindex)

Long-running sidecar containers watch filesystem mounts and trigger the indexer
subprocess on changes, one sidecar per corpus. They are **independent containers**:
nothing coordinates them, so one can fail while the others keep working. Start only the
ones a machine has a corpus for, e.g. `docker compose up -d obsidian-watcher repo-watcher-public`.

| Sidecar | Watches | Watcher config | Triggers | Collection |
|---|---|---|---|---|
| `repo-watcher-work` | `/repos` | `watcher-repos.yaml` | `index_repos.py --config /app/repos-work.yaml` | `code-work__jina` |
| `repo-watcher-public` | `/repos` | `watcher-repos-public.yaml` | `index_repos.py --config /app/repos-public.yaml` | `code-public__jina` |
| `obsidian-watcher` | `/vault` | `watcher-obsidian.yaml` | `index_obsidian.py --config /app/indexer.yaml` | `notes-work`, `notes-personal` |

The two repo watchers are the **same image watching the same mount**. What separates them
is which yaml is bind-mounted onto `/app/watcher.yaml`.

The watcher and the indexer both ignore file symlinks in repositories, so targets outside
the repo, such as mutable client configuration, cannot enter the code corpus.

### Private configs

The real `indexer.yaml`, `repos-*.yaml` and `watcher-*.yaml` name private folders and
repositories, so git ignores them here. To keep them versioned in a private repository,
point these at that folder in this directory's `.env`:

```bash
QDRANT_CONFIG_DIR=/path/to/private-repo/config/qdrant-mcp
QDRANT_MCP_CONFIG=/path/to/private-repo/config/qdrant-mcp/servers.json
```

They default to `./indexer` and `./servers.json`. Copy each `*.example` to start.

The containers mount these files, but most are read only at startup. Restart the watcher
after changing its repo list, skip rules or `watcher-*.yaml`, and `qdrant-mcp` after changing
`servers.json`.

The containers also need `VAULT_PATH` (the vault) and `REPOS_BASE` (the folder holding the
repositories), in the environment or in `.env`. `run.sh` reads both from `~/ai/local.yaml`.

### Moving state from an older setup

The watchers read their state from the `indexer-state` volume. State kept anywhere else has
to be copied in before a watcher first starts, or it re-embeds its whole corpus and leaves
the points of files removed meanwhile. Stop the old watcher first:

```bash
docker run --rm -v "$PWD/indexer:/from:ro" -v qdrant-mcp_indexer-state:/state alpine \
  cp /from/.index_repos_state_public.json /state/
```

### Embedding hardware

Each machine sets what its repo indexer and watchers embed on, in this directory's `.env`:

| `INDEXER_ACCEL` | Embeds through | Needs |
|---|---|---|
| `cpu` | ONNX Runtime's CPU provider | — |
| `nvidia` | CUDA | NVIDIA container runtime |
| `intel` | OpenVINO, on the iGPU | Docker Desktop on WSL2 |

It is required. Without it every `docker compose` command in this directory stops with an
error, and an indexer whose hardware doesn't start stops instead of switching to the CPU.
OpenVINO itself runs the few operators it doesn't support on the CPU.

Each value names a file in `accel/` that sets the image, devices and limits. To support
other hardware, add a file there and a build target of the same name in `indexer/Dockerfile`.

On a Core Ultra 7 365, `intel` ran about 7x faster than `cpu` on mixed-length jina chunks.
The notes indexer uses the CPU image everywhere, which is fast enough for markdown.

### Cadence

Differs between code and notes — code changes arrive in build-sized bursts, note edits do not.

| Sidecar | Poll | Debounce | Min interval |
|---|---|---|---|
| `repo-watcher-work`, `repo-watcher-public` | 30s | 300s | 600s |
| `obsidian-watcher` | 2s | 30s | 60s |

### Why one lane can freeze while the others are fine

Each watcher's lockfile lives in **its own container's writable layer**:

| Sidecar | Lockfile |
|---|---|
| `repo-watcher-work` | `/app/.watcher-repos.lock` |
| `repo-watcher-public` | `/app/.watcher-repos-public.lock` |
| `obsidian-watcher` | `/app/.watcher.lock` |

A stale lock is therefore invisible to the other containers and produces no global symptom.
This is exactly how `code-work__jina` went 35 days without an update while `code-public__jina`
kept indexing normally. When a collection looks stale, check that watcher's lock and logs
specifically — a healthy sibling proves nothing.

`lockfile present` in the log is normal while a run is in progress. Before treating the lock
as stale, check its age and that no indexer is running:

```bash
docker exec <watcher> ls -la /app/
docker top <watcher>
```

A lock older than 2 hours (`lock_stale_seconds`) is reclaimed on the watcher's next trigger.
To clear one sooner, remove that file with `docker exec <watcher> rm`; a restart keeps it.

Index state, by contrast, lives in the `indexer-state` named volume, mounted at `/state`
(`INDEXER_STATE_DIR`) in every indexer and watcher, so it survives container replacement
(`.index_repos_state_work.json`, `.index_repos_state_public.json`, `.index_state.json`).
It is deliberately **not** under `REPOS_BASE`: the repo watchers poll that tree, so state
written there would look like a source change and start another run. Being a volume, it
is removed with `docker compose down -v`, alongside `qdrant-data`, which keeps it from
describing vectors that no longer exist. To inspect it:
`docker run --rm -v qdrant-mcp_indexer-state:/state alpine ls -la /state`.

Each repo watcher walks only the repos its indexer config lists (`repos_base` + `repos`),
not the whole of `watch_path`, so the poll covers exactly what the indexer reads.

Each sidecar config file (`watcher-*.yaml`) defines:
- `watch_path` — where in the container to watch
- `watched_extensions` — optional fallback: file extensions that wake the watcher when the indexer config is neither a repo nor a vault config. Otherwise the file filter comes from the indexer config (`filters.py`), so only changes to files the indexer would index wake the watcher
- `indexer_cmd` — command to run on debounced trigger
- `debounce_seconds`, `min_interval_seconds`, `poll_interval_seconds`, `idle_only` — tuning knobs
- `lockfile` — distinct per sidecar so concurrent watchers don't fight

### Critical detail: PollingObserver on Windows + Docker

The watcher uses `watchdog.observers.polling.PollingObserver`, not native inotify. Docker Desktop on Windows + WSL2 does not reliably propagate inotify events across the bind-mount boundary — polling is the only thing that actually works on that host topology. On Linux hosts you could swap to the native observer.

### Adding a watcher for a new scope

1. Add a `<name>-watcher` service to `docker-compose.yml` mounting the source path + a yaml config
2. Copy `watcher-obsidian.yaml.example` (notes) or `watcher-repos.yaml.example` (code) as the starting schema
3. Point `indexer_cmd` at the corresponding indexer + config
4. `docker compose up -d --build <name>-watcher`

## Future Work

- [x] ~~Automate re-indexing via launchd/cron schedule~~ — done via watcher sidecars (see above)
- [x] ~~Evaluate upgrading to a larger embedding model~~ — code collections migrated to
      `jina-embeddings-v2-base-code` (768d); the superseded 384d collections were deleted 2026-08-18
- [x] Route vault notes outside the work folder into `notes-personal` on home machines
- [ ] Evaluate a larger model for **notes** too — `notes-work` is still 384d MiniLM
- [ ] Per-watcher staleness alert — a frozen lane is currently silent (see the lockfile note above)
- [ ] Add AI skills + memory indexing
- [ ] Migrate Qdrant DB to Synology NAS
- [ ] Linux host variant of the watcher using native inotify observer

## Related tools

- **[graphify](https://github.com/safishamsi/graphify)** — complementary to qdrant code collections. Where qdrant code collections answer "find code semantically similar to X," graphify builds a structural call/dependency graph that answers "where is X called from / what's the path between A and B." Lives as a host-side CLI + MCP, separate from this Compose stack. Setup guide (dual-mode workspace + per-repo deployment, auto-rebuild via git hooks): [Graphify workspace tooling (ai repo)](https://github.com/bobthearsonist/ai/blob/main/scripts/graphify/README.md). Use both: qdrant for semantic recall, graphify for structural navigation.
