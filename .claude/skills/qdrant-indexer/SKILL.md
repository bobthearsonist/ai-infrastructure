---
name: qdrant-indexer
description: Run and configure the Qdrant repository and Obsidian indexers in mcps/qdrant-mcp, which feed semantic search. Use when adding or removing an indexed repository, changing which collection a vault folder goes to, indexing again, setting the indexers up on another machine or GPU, or when the index is known to be stale or to lack data. To search, or after an empty search, use qdrant-search.
---

# Qdrant Indexer

Read [`mcps/qdrant-mcp/README.md`](../../../mcps/qdrant-mcp/README.md) first. It covers setup,
collections, watchers and embedding hardware. This skill adds which file to change, how to run the
indexers safely, and what to ask the user. Paths and commands start at the repository root.

## Use the checkout that is running

Work in the checkout the containers were started from:

```bash
docker inspect -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' qdrant-mcp
```

Don't run compose or `run.sh` from another worktree. It lacks the ignored `.env` and config files,
but its compose project has the same name, so it can replace the running containers.

## Choose the file

| Change | File |
|---|---|
| Vault folder to collection routing | `mcps/qdrant-mcp/indexer/indexer.yaml` |
| Repositories in code search | `mcps/qdrant-mcp/indexer/repos-public.yaml` or `repos-work.yaml` |
| MCP servers over the collections | `mcps/qdrant-mcp/servers.json` |
| Code, compose files, examples, docs | tracked files in `mcps/qdrant-mcp/` |

A machine can keep the first three elsewhere
([Private configs](../../../mcps/qdrant-mcp/README.md#private-configs)). To see the files in use
without opening `.env`, list the mounts of `qdrant-mcp` or of the watcher concerned:

```bash
docker inspect -f '{{json .Mounts}}' obsidian-watcher
```

Collection names can differ from the README's table. `COLLECTION_NAME` in `servers.json` decides
which one a server searches.

This repository is public: never put employer, vault, folder or private repository names in a
tracked file.

## Run

```bash
bash mcps/qdrant-mcp/indexer/run.sh obsidian
REPOS_CONFIG=repos-public.yaml bash mcps/qdrant-mcp/indexer/run.sh repos
```

- Set `REPOS_CONFIG` on every `repos` run. Without it the run uses `repos-work.yaml`, which not
  every machine has.
- After changing the routing or a repository list, run the indexer that reads that file to see the
  result, then restart its watcher so that it follows the change.
- Removing a repository from its list keeps its points. Delete them from the collection by
  `metadata.repo`, with the user's OK. The index state still lists its files, so if it is added
  back later, only `--force` brings unchanged files back.
- Ask before using `--force`. For code on a CPU it can take hours.
- If compose reports that `INDEXER_ACCEL` is missing, ask the user which value to use and let them
  edit `mcps/qdrant-mcp/.env`.

Restarting or recreating these containers affects every session on the machine. If the
`resource-coordination` skill is installed, load it and claim the `qdrant-mcp` stack first.

## Stale results

Check the watcher behind that collection, and follow
[Why one lane can freeze](../../../mcps/qdrant-mcp/README.md#why-one-lane-can-freeze-while-the-others-are-fine)
before removing a lock.
