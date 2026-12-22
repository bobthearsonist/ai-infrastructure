---
name: qdrant-indexer
description: >-
  Run and configure the Qdrant repo and Obsidian indexers behind semantic
  search. Use when adding or removing an indexed repository, changing which
  collection a vault folder goes to, re-indexing, setting the indexers up on
  another machine or GPU, or when semantic search returns stale or missing
  results.
---

# Qdrant Indexer

The code and its documentation are in the public ai-infrastructure repository,
`mcps/qdrant-mcp/`. Read its `README.md` before changing setup, embedding hardware,
MCP servers or watchers. This skill covers only what is private to this deployment.

## Where to edit

| Change | File |
|---|---|
| Vault folder to collection routing | the private `config/qdrant-mcp/<machine>/indexer.yaml` |
| Repositories in code search | same folder, `repos-public.yaml` or `repos-work.yaml` |
| MCP servers over the collections | same folder, `servers.json` |
| Code, compose files, examples, docs | ai-infrastructure `mcps/qdrant-mcp/` |

ai-infrastructure is public: never put employer, vault, folder or private
repository names in it. `config/qdrant-mcp/README.md` says how a machine picks
its folder.

## Collections

| Collection | MCP server | Holds |
|---|---|---|
| `notes-work` | `qdrant-notes-work` | the `0 Work` vault folder |
| `notes-personal` | `qdrant-notes-personal` | every other vault note; home machine only |
| `code-work__jina` | `qdrant-code-work` | work repositories; empty on the home machine |
| `code-public__jina` | `qdrant-code-public` | personal repositories |

Check live names with `curl -s http://localhost:6333/collections`.

## Run

From `mcps/qdrant-mcp/indexer/`, always through `run.sh`:

```bash
./run.sh obsidian
REPOS_CONFIG=repos-public.yaml ./run.sh repos
```

- `run.sh repos` indexes the **work** corpus unless `REPOS_CONFIG` says otherwise.
- Runs are incremental, and the watchers do them on their own within about 15
  minutes. Add `--dry-run` to preview.
- After changing vault routing, run `./run.sh obsidian --force`. Unchanged notes
  are skipped otherwise and stay in the old collection.
- Use `--force` for nothing else without asking: a full code re-embed
  can take hours on a CPU.
- `INDEXER_ACCEL=cpu|nvidia|intel` in `mcps/qdrant-mcp/.env` sets what a machine
  embeds on. It has no default; if compose reports it missing, ask the user which
  to use. The user edits that file: agents may not read it.

Restarting or recreating these containers affects every session: load
`resource-coordination` and claim `docker:qdrant-mcp` first.

## Stale results

Each watcher can freeze on its own while the others look healthy. Check
`docker logs --tail 30 <watcher>` for the collection concerned. Repeated
`lockfile present` with no `triggering reindex` means an orphaned lock; the README
section on frozen lanes gives its path. `docker restart` does not clear it.
