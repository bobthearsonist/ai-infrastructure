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
- `repos_base` in `repos.yaml` is `/repos` (Docker mount path), NOT the host path.
- Host paths come from `~/ai/local.yaml` (read by `run.sh` via `yq`).
- Long-running: use `--timeout 600000` and grep summary lines from output.
- Indexers are **incremental** -- unchanged files skipped via state files.

## File Locations

| File | Purpose |
|---|---|
| `mcps/qdrant-mcp/indexer/run.sh` | Entry point -- always use this |
| `mcps/qdrant-mcp/indexer/repos.yaml` | Repo indexer config (which repos, skip patterns) |
| `mcps/qdrant-mcp/indexer/indexer.yaml` | Obsidian indexer config (collections, routing) |
| `mcps/qdrant-mcp/indexer/.index_repos_state.json` | Repo indexer state (file hashes) |
| `mcps/qdrant-mcp/indexer/.index_state.json` | Obsidian indexer state (file hashes) |
| `mcps/qdrant-mcp/servers.json` | MCP server-to-collection mapping |
| `mcps/qdrant-mcp/docker-compose.yml` | Docker services |
| `~/ai/local.yaml` | Machine-specific paths |

All paths above are relative to `C:\src\ai-infrastructure\`.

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

| Collection | Content | MCP Server | SSE Endpoint |
|---|---|---|---|
| `code` | Git repo source code | `qdrant-code` | `http://localhost:7020/servers/qdrant-code/sse` |
| `work` | Obsidian work notes | `qdrant-work` | `http://localhost:7020/servers/qdrant-work/sse` |
| `personal` | Obsidian personal notes | `qdrant-personal` | `http://localhost:7020/servers/qdrant-personal/sse` |

All collections use: `all-MiniLM-L6-v2`, 384 dimensions, cosine distance, named vector `fast-all-minilm-l6-v2`.

## Managing Repo Indexes

### Add a repo

1. Edit `repos.yaml` -- add or uncomment the repo name under `repos:`
2. Verify the repo directory exists under `repos.base_path` from `~/ai/local.yaml`
3. Run `bash run.sh repos`

### Remove a repo

1. Comment out or delete the repo name from `repos.yaml`
2. Run `bash run.sh repos` -- cleanup logic auto-deletes orphaned points from Qdrant

### Re-index a single repo

Delete its entries from the state file, then run incremental:

```bash
# Remove repo state entries (PowerShell)
$state = Get-Content .index_repos_state.json | ConvertFrom-Json
$state.PSObject.Properties | Where-Object { $_.Name -like 'REPO_NAME::*' } | ForEach-Object { $state.PSObject.Properties.Remove($_.Name) }
$state | ConvertTo-Json -Depth 10 | Set-Content .index_repos_state.json
```

Then run `bash run.sh repos`.

### repos.yaml config keys

| Key | Description |
|---|---|
| `repos` | List of directory names to index (must exist under `repos_base`) |
| `skip_dirs` | Directories to skip (`.git`, `node_modules`, `bin`, `obj`, etc.) |
| `skip_files` | Specific files to skip (`package-lock.json`, etc.) |
| `skip_extensions` | Binary/generated extensions to skip (42 entries) |
| `index_extensions` | Text extensions to index (48 entries: `.py`, `.ts`, `.cs`, `.yaml`, `.md`, etc.) |
| `index_filenames` | Specific filenames to always index (`Dockerfile`, `CLAUDE.md`, etc.) |
| `max_chunk_chars` | Max chunk size in characters (default: 1200) |

Code chunking is language-aware -- splits on class/function boundaries for Python, TS, C#, Go, Rust, Ruby, Shell. Falls back to paragraph-based for unknown languages.

## Managing Obsidian Indexes

### indexer.yaml config keys

| Key | Description |
|---|---|
| `collections` | Collections to create/use (e.g., `[work]` or `[work, personal]`) |
| `routing` | Map of collection name to list of folder prefixes |
| `skip_dirs` | Folders to skip (`.obsidian`, `.trash`, `Templates`, etc.) |
| `skip_unrouted` | `true` = skip files not matching any route; `false` = index them |
| `default_collection` | Collection for unrouted files (required when `skip_unrouted: false`) |
| `embedding.max_chunk_chars` | Max chunk size (default: 800) |

### Route more folders to a collection

Edit `indexer.yaml` routing:

```yaml
routing:
  work:
    - "0 Work"
    - "Projects"       # add folder prefix here
```

### Enable personal collection (home machine)

1. Edit `indexer.yaml`:
   ```yaml
   collections:
     - work
     - personal
   skip_unrouted: false
   default_collection: personal
   ```
2. Add `qdrant-personal` to `servers.json` (copy from `servers.json.example`)
3. Rebuild MCP container: `docker compose up -d --build qdrant-mcp`
4. Run `bash run.sh obsidian --force`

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
        "EMBEDDING_MODEL": "sentence-transformers/all-MiniLM-L6-v2"
      }
    }
  }
}
```

After editing `servers.json`, restart the MCP container: `docker compose restart qdrant-mcp`

Each server exposes two MCP tools: `qdrant-<name>_qdrant-find` (search) and `qdrant-<name>_qdrant-store` (store).

## Checking Index Status

### Collection overview

```bash
curl -s http://localhost:6333/collections/code | python -m json.tool
```

### Count points per repo

```bash
curl -s -X POST "http://localhost:6333/collections/code/points/count" \
  -H "Content-Type: application/json" \
  -d '{"filter":{"must":[{"key":"metadata.repo","match":{"value":"REPO_NAME"}}]},"exact":true}'
```

### Count state file entries

```powershell
Select-String -Path '.index_repos_state.json' -Pattern 'REPO_NAME::' -SimpleMatch | Measure-Object | Select-Object -ExpandProperty Count
```

### Health check

```bash
curl http://localhost:6333/healthz           # Qdrant
curl http://localhost:7020/status             # mcp-proxy
```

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
