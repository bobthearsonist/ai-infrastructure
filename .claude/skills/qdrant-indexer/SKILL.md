---
name: qdrant-indexer
description: >-
  Run the Qdrant repo and Obsidian indexers for RAG semantic search.
  Use when indexing Git repositories or Obsidian vault into Qdrant,
  adding/removing repos from the index, re-indexing, checking index status,
  or troubleshooting indexer Docker containers. Triggers on "index repos",
  "qdrant index", "re-index", "add repo to qdrant", "indexer", "run indexer",
  "repo indexer", "obsidian indexer", "index status", "qdrant collection".
---

# Qdrant Indexer

Manage Qdrant-based RAG indexes for Git repositories and Obsidian vault content.

For initial stack setup and deployment, see [references/setup.md](references/setup.md).

## Critical Rules

- **ALWAYS use `run.sh`** to run indexers. NEVER manually construct `docker compose` commands.
- **NEVER set `MSYS_NO_PATHCONV` yourself** -- `run.sh` handles it after `yq` calls.
- `repos_base` in `repos-work.yaml` / `repos-public.yaml` is `/repos` (Docker mount path), NOT the host path.
- **Verify collection names against the live API before acting** -- `curl -s http://localhost:6333/collections`.
  Collection names in docs go stale; the API does not.
- Host paths come from `~/ai/local.yaml` (read by `run.sh` via `yq`).
- Long-running: use `--timeout 600000` and grep summary lines from output.
- Indexers are **incremental** -- unchanged files skipped via state files.

## File Locations

| File | Purpose |
|---|---|
| `mcps/qdrant-mcp/indexer/run.sh` | Entry point -- always use this |
| `mcps/qdrant-mcp/indexer/repos-work.yaml` | **Work** repo indexer config -> `code-work__jina` |
| `mcps/qdrant-mcp/indexer/repos-public.yaml` | **Public** repo indexer config -> `code-public__jina` |
| `mcps/qdrant-mcp/indexer/indexer.yaml` | Obsidian indexer config (collections, routing) |
| `mcps/qdrant-mcp/indexer/.index_repos_state_work.json` | Work repo state (file hashes) |
| `mcps/qdrant-mcp/indexer/.index_repos_state_public.json` | Public repo state (file hashes) |
| `mcps/qdrant-mcp/indexer/.index_state.json` | Obsidian indexer state (file hashes) |
| `mcps/qdrant-mcp/servers.json` | MCP server-to-collection mapping |
| `mcps/qdrant-mcp/docker-compose.yml` | Docker services |
| `~/ai/local.yaml` | Machine-specific paths |

All paths above are relative to `C:\src\ai-infrastructure\`.

There is **no `repos.yaml` and no `.index_repos_state.json`** on this machine. `repos.yaml` is the
legacy single-corpus config; it was split into `repos-work.yaml` / `repos-public.yaml`. A stale
`repos.yaml` file is still present in the indexer directory but nothing is wired to it.

### Choosing a corpus: REPOS_CONFIG

`docker-compose.yml` mounts the selected host config *as* `/app/repos.yaml` inside the container:

```yaml
- ./indexer/${REPOS_CONFIG:-repos-work.yaml}:/app/repos.yaml:ro
```

So `REPOS_CONFIG` selects which corpus `run.sh repos` indexes, and it **defaults to
`repos-work.yaml`**. To index the public corpus instead:

```bash
REPOS_CONFIG=repos-public.yaml bash run.sh repos
```

The container path is always `/app/repos.yaml`; only the host file behind it changes. That is why
`run.sh` can hardcode `--config /app/repos.yaml` and still index either corpus.

### State file naming (and a live footgun)

`index_repos.py` derives the state filename from the **config file stem**, not from the collection:

| Config passed to `index_repos.py` | State file written |
|---|---|
| `repos-work.yaml` | `.index_repos_state_work.json` |
| `repos-public.yaml` | `.index_repos_state_public.json` |
| `repos.yaml` (legacy) | `.index_repos_state.json` |

The **watchers** pass `--config /app/repos-work.yaml` (and `-public`) directly, so they correctly
read and write the per-corpus state files, which are bind-mounted read-write.

The **one-shot `repo-indexer`** used by `run.sh` sees the config as `/app/repos.yaml`, so it resolves
to `.index_repos_state.json` — a file that does not exist and is not bind-mounted. Consequence:
`bash run.sh repos` performs a **full re-embed** of the corpus and discards its state when the
container exits. Prefer letting the watcher do incremental work; use `run.sh repos` only when a full
rebuild is actually intended.

## Running the Indexers

Use the workdir parameter, never `cd`:

```
workdir: C:\src\ai-infrastructure\mcps\qdrant-mcp\indexer
timeout: 600000
```

| Command | Description |
|---|---|
| `bash run.sh repos` | Incremental repo index |
| `bash run.sh repos --force` | Full repo re-index (ignores state) |
| `bash run.sh repos --dry-run` | Preview what would be indexed |
| `bash run.sh obsidian` | Incremental Obsidian index |
| `bash run.sh obsidian --force` | Full Obsidian re-index |
| `bash run.sh obsidian --dry-run` | Preview Obsidian indexing |

## Collections

Verified against the live API on 2026-08-18 (`curl -s http://localhost:6333/collections`).

| Collection | Content | MCP Server | Model | Dim | Named vector |
|---|---|---|---|---|---|
| `code-work__jina` | Work repo source code | `qdrant-code-work` | `jinaai/jina-embeddings-v2-base-code` | 768 | `fast-jina-embeddings-v2-base-code` |
| `code-public__jina` | Personal/public repo source code | `qdrant-code-public` | `jinaai/jina-embeddings-v2-base-code` | 768 | `fast-jina-embeddings-v2-base-code` |
| `notes-work` | Obsidian work notes | `qdrant-notes-work` | `all-MiniLM-L6-v2` | 384 | `fast-all-minilm-l6-v2` |
| `personal` | Obsidian personal notes (empty on this machine) | `qdrant-personal` | `all-MiniLM-L6-v2` | 384 | `fast-all-minilm-l6-v2` |

All use cosine distance. **There is no collection named `code` or `work`, and no MCP server named
`qdrant-code` or `qdrant-work`** — those names are from the pre-2026-06 layout and will fail.

> **Do not assume one model.** The code collections migrated to jina 768d on 2026-06-19; the notes
> collections are still MiniLM 384d. A collection's vector name and dimension must match the model
> that wrote it, or writes are rejected.

### Orphaned MiniLM collections — deleted 2026-08-18

`code-work` (688,842 pts) and `code-public` (68,283 pts) were the pre-migration MiniLM 384d indexes,
kept as a rollback net after the 2026-06-19 jina migration. They held **1.9 GB — 65% of the store**.
Nothing wrote to them and no MCP server read them, and the migration note's own disposal condition
("drop after living with jina") had been met for two months. Dropped 2026-08-18; storage went
2.9 GB → 1017 MB.

Before dropping any collection, confirm nothing live points at it — check every `COLLECTION_NAME` in
`servers.json` and every `qdrant_collection` in the indexer yamls. A bare name appearing only in a
comment or an eval fixture is not a live pointer.

The authoritative collection-to-server mapping lives in
`mcps/qdrant-mcp/servers.json` (`COLLECTION_NAME` / `EMBEDDING_MODEL` per server) — read it rather
than trusting this table if the two ever disagree.

## Managing Repo Indexes

### Add a repo

1. Edit `repos-work.yaml` (or `repos-public.yaml`) -- add or uncomment the repo name under `repos:`
2. Verify the repo directory exists under `repos.base_path` from `~/ai/local.yaml`
3. The watcher picks the change up automatically. To force it now, run `bash run.sh repos`
   (prefix `REPOS_CONFIG=repos-public.yaml` for the public corpus) -- note the full-re-embed caveat above.

### Remove a repo

1. Comment out or delete the repo name from `repos-work.yaml` / `repos-public.yaml`
2. Run the indexer once -- cleanup logic auto-deletes orphaned points from Qdrant

### Re-index a single repo

Delete its entries from the state file, then run incremental:

```powershell
# Remove repo state entries (PowerShell) -- use the state file for YOUR corpus
$f = '.index_repos_state_work.json'   # or .index_repos_state_public.json
$state = Get-Content $f | ConvertFrom-Json
$state.PSObject.Properties | Where-Object { $_.Name -like 'REPO_NAME::*' } | ForEach-Object { $state.PSObject.Properties.Remove($_.Name) }
$state | ConvertTo-Json -Depth 10 | Set-Content $f
```

The watcher will re-index on its next change-triggered run. Because `run.sh repos` resolves to a
different (non-existent) state file, it will NOT honour this surgical edit -- it re-embeds everything.

### repos-work.yaml / repos-public.yaml config keys

| Key | Description |
|---|---|
| `repos` | List of directory names to index (must exist under `repos_base`) |
| `skip_dirs` | Directories to skip (`.git`, `node_modules`, `bin`, `obj`, etc.) |
| `skip_files` | Specific files to skip (`package-lock.json`, etc.) |
| `skip_extensions` | Binary/generated extensions to skip (42 entries) |
| `index_extensions` | Text extensions to index (48 entries: `.py`, `.ts`, `.cs`, `.yaml`, `.md`, etc.) |
| `index_filenames` | Specific filenames to always index (`Dockerfile`, `CLAUDE.md`, etc.) |
| `max_chunk_chars` | Max chunk size in characters (default: 1200) |
| `qdrant_collection` | Target collection (`code-work__jina` / `code-public__jina`) |
| `embedding.model` / `embedding.vector_name` | Must match the collection's named vector |

Code chunking is language-aware -- splits on class/function boundaries for Python, TS, C#, Go, Rust, Ruby, Shell. Falls back to paragraph-based for unknown languages.

## Managing Obsidian Indexes

### indexer.yaml config keys

| Key | Description |
|---|---|
| `collections` | Collections to create/use -- currently `[notes-work]` on this machine |
| `routing` | Map of collection name to list of folder prefixes |
| `skip_dirs` | Folders to skip (`.obsidian`, `.trash`, `Templates`, etc.) |
| `skip_unrouted` | `true` = skip files not matching any route; `false` = index them |
| `default_collection` | Collection for unrouted files (required when `skip_unrouted: false`) |
| `embedding.max_chunk_chars` | Max chunk size (default: 800) |

### Route more folders to a collection

Edit `indexer.yaml` routing:

```yaml
routing:
  notes-work:
    - "0 Work"
    - "Projects"       # add folder prefix here
```

The live config routes only `"0 Work"` into `notes-work`, with `skip_unrouted: true`.

### Enable personal collection (home machine)

The `personal` collection and the `qdrant-personal` MCP server **already exist** on this machine --
the collection is simply empty (0 points) because `skip_unrouted: true` and nothing routes to it.
To start populating it:

1. Edit `indexer.yaml`:
   ```yaml
   collections:
     - notes-work
     - personal
   skip_unrouted: false
   default_collection: personal
   ```
2. `servers.json` already contains `qdrant-personal` (MiniLM 384d) -- no change needed
3. Run `bash run.sh obsidian --force`

## Managing MCP Servers (servers.json)

Each entry in `servers.json` creates a named MCP server backed by one Qdrant collection:

```json
{
  "mcpServers": {
    "qdrant-<name>": {
      "command": "mcp-server-qdrant",
      "args": [],
      "env": {
        "QDRANT_URL": "http://qdrant:6333",
        "COLLECTION_NAME": "<collection>",
        "EMBEDDING_MODEL": "jinaai/jina-embeddings-v2-base-code"
      }
    }
  }
}
```

`EMBEDDING_MODEL` **must match the model that wrote the collection** -- `jinaai/jina-embeddings-v2-base-code`
for the `*__jina` code collections, `sentence-transformers/all-MiniLM-L6-v2` for `notes-work` and
`personal`. A mismatch produces a vector-name/dimension error at query time, not at startup.

After editing `servers.json`, restart the MCP container: `docker compose restart qdrant-mcp`

Each server exposes two MCP tools: `qdrant-<name>_qdrant-find` (search) and `qdrant-<name>_qdrant-store` (store).

## Checking Index Status

### List all collections (do this first)

```bash
curl -s http://localhost:6333/collections
```

### Collection overview

```bash
curl -s http://localhost:6333/collections/code-work__jina | python -m json.tool
```

Use `python`, never `python3` -- on this machine `python3` is the Microsoft Store stub and exits 49
with no output.

### Count points per repo

```bash
curl -s -X POST "http://localhost:6333/collections/code-work__jina/points/count" \
  -H "Content-Type: application/json" \
  -d '{"filter":{"must":[{"key":"metadata.repo","match":{"value":"REPO_NAME"}}]},"exact":true}'
```

### Count state file entries

```powershell
Select-String -Path '.index_repos_state_work.json' -Pattern 'REPO_NAME::' -SimpleMatch | Measure-Object | Select-Object -ExpandProperty Count
```

### Is the watcher actually running?

```bash
docker logs --tail 30 repo-watcher-work
```

A healthy run logs `triggering reindex: ...` then `reindex complete in NNNs`. Repeated
`lockfile present; another indexer run in progress, skipping` with no intervening `triggering
reindex` means the index is **frozen behind a stale lock** -- see Troubleshooting.

### Health check

```bash
curl http://localhost:6333/healthz           # Qdrant
curl http://localhost:7020/status             # mcp-proxy
```

### Seeing inside the single MCP container

One `qdrant-mcp` container serves **all four** MCP servers — that is how `mcp-proxy` works (it hosts
N servers from one `servers.json`, each at `/servers/<name>/sse`), not a merge of things that used
to be separate. The cost is that `docker ps` shows one container, so per-server state is invisible
there. It is not actually hidden — it is just not surfaced:

```bash
# Per-server state + when the API was last touched. This is the one you want.
MSYS_NO_PATHCONV=1 curl -s http://localhost:7020/status
```

```json
{"api_last_activity":"2026-08-17T18:15:35Z",
 "server_instances":{"qdrant-notes-work":"configured","qdrant-code-work":"configured",
                     "qdrant-code-public":"configured","qdrant-personal":"configured"}}
```

`api_last_activity` is a staleness signal in its own right — if it is days old, nothing has queried
through the proxy since then.

**Qdrant ships a web UI.** Collections, point counts, payload inspection, and a search playground:

```
http://localhost:6333/dashboard
```

**A per-server poller already runs.** `mcpx-mcp-status-1` hits `stdio-proxy:7030/status` every 30s
and prints one ✅/❌ line per server. Its output only goes to its own logs:

```bash
docker logs --tail 5 mcpx-mcp-status-1
```

> `MSYS_NO_PATHCONV=1` matters on the curl above: Git Bash rewrites a leading `/status` into
> `C:/Program Files/Git/status`.

## Troubleshooting

| Problem | Solution |
|---|---|
| Git Bash path mangling | `run.sh` sets `MSYS_NO_PATHCONV=1` -- never bypass it |
| Network errors | `docker network ls \| grep mcpx_ai-infrastructure` |
| Qdrant down | `curl http://localhost:6333/healthz` |
| GPU not available | Repo indexer falls back to CPU automatically (batch 32 vs 256) |
| State mismatch | Delete state file + run with `--force` |
| Points not deleted after removing repo | Run indexer once -- cleanup happens at end of run |
| Collection not found by MCP | Verify `servers.json` `COLLECTION_NAME` matches actual collection |
| Vector name / dimension error at query time | `EMBEDDING_MODEL` in `servers.json` doesn't match the model that wrote the collection |
| Index silently stale; logs repeat `lockfile present` | **Stale lockfile** -- see below |

### Stale lockfile (silent multi-week freeze)

Observed 2026-07-14 -> 2026-08-18: `repo-watcher-work` logged `lockfile present; another indexer run
in progress, skipping` repeatedly across 35 days while indexing nothing. A crashed run left a
zero-byte `/app/.watcher-repos.lock` behind, and the watcher trusted it forever. Nothing alerted --
searches simply returned quietly stale results.

The lockfile lives in the **container's writable layer**, not a bind mount, so
`docker restart` does NOT clear it. Diagnose and clear:

```bash
# Confirm the lock and its age -- an old mtime means it's orphaned
MSYS_NO_PATHCONV=1 docker exec repo-watcher-work ls -la /app/.watcher-repos.lock

# Clear it (MSYS_NO_PATHCONV is required or Git Bash mangles /app into C:/Program Files/Git/app)
MSYS_NO_PATHCONV=1 docker exec repo-watcher-work rm -f /app/.watcher-repos.lock
```

`watcher.py` now applies a 2h TTL (`lock_stale_seconds`, default 7200) and reclaims an over-age lock
automatically, logging `lockfile is N.Nh old (> 2.0h TTL); assuming it was orphaned...`. The
public-corpus equivalent is `repo-watcher-public` with the same lock path.

Note the watcher's own timing: `debounce_seconds: 300`, `min_interval_seconds: 600`,
`poll_interval_seconds: 30`. After clearing a lock, expect **up to ~15 minutes** before a reindex
actually starts -- that is normal, not a second failure.
