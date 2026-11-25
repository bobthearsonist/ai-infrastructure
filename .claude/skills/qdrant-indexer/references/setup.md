# Qdrant RAG Stack: Initial Setup

First-time deployment of the Qdrant semantic search stack. Only needed once per machine.

## Prerequisites

- Docker Desktop with Compose v2
- NVIDIA GPU + drivers (optional, for GPU-accelerated repo indexing)
- `yq` CLI installed (used by `run.sh` to read `local.yaml`)
- Git Bash (Windows) or bash (macOS/Linux)

## 1. Machine-specific paths

Create or update `~/ai/local.yaml` with paths for this machine:

```yaml
obsidian:
  vault_path: C:\Users\<user>\Obsidian   # root holding every vault (or /Users/<user>/Obsidian)
  default_vault: <vault>                 # the vault the indexer reads

repos:
  base_path: C:\src                      # or /Users/<user>/Repositories
```

These are read by `run.sh` and exported as `VAULT_PATH` / `REPOS_BASE` for Docker volume mounts. `VAULT_PATH` is the default vault (`vault_path/default_vault`), resolved by `obsidian-notes/scripts/vault.sh --default`; a legacy config without `default_vault` uses `vault_path` as-is.

## 2. Docker network

The stack requires an external network (shared with other MCP containers):

```bash
docker network create mcpx_ai-infrastructure
```

## 3. Config files from examples

```bash
cd /path/to/ai-infrastructure/mcps/qdrant-mcp

# MCP server config
cp servers.json.example servers.json
# Edit to enable/disable qdrant-work, qdrant-code, qdrant-personal

# Obsidian indexer config
cp indexer/indexer.yaml.example indexer/indexer.yaml
# Edit collections, routing, skip_unrouted for this machine

# Repo indexer config
cp indexer/repos.yaml.example indexer/repos.yaml
# Uncomment repos that are checked out on this machine
```

### Work machine config (Windows)

`servers.json` -- enable `qdrant-work` and `qdrant-code` only.

`indexer.yaml`:
```yaml
collections: [work]
routing:
  work: ["0 Work"]
skip_unrouted: true
```

### Home machine config (macOS)

`servers.json` -- enable all three: `qdrant-work`, `qdrant-code`, `qdrant-personal`.

`indexer.yaml`:
```yaml
collections: [work, personal]
routing:
  work: ["0 Work"]
skip_unrouted: false
default_collection: personal
```

## 4. Create indexer state files

The indexer state files must exist before the first run (Docker bind-mounts them):

```bash
echo '{}' > indexer/.index_state.json
echo '{}' > indexer/.index_repos_state.json
```

## 5. Build and start the stack

```bash
cd /path/to/ai-infrastructure/mcps/qdrant-mcp

# Start Qdrant + MCP proxy (always running)
docker compose up -d --build

# Verify health
curl http://localhost:6333/healthz    # Qdrant
curl http://localhost:7020/status     # mcp-proxy
```

The indexer containers are NOT started with `up -d` — they run on-demand via `run.sh` (Docker Compose profiles `obsidian` and `repos`).

## 6. First-time indexing

```bash
cd indexer

# Index Obsidian vault (CPU, ~30 seconds)
bash run.sh obsidian

# Index repositories (GPU if available, ~2-5 minutes depending on repo count)
bash run.sh repos
```

Both indexers auto-create their collections on first run if they don't exist.

## Architecture

```
┌─────────────────────────────────────────────┐
│  Docker Compose Stack                       │
│                                             │
│  ┌──────────┐    ┌──────────────────────┐   │
│  │  qdrant   │◄───│  qdrant-mcp          │   │
│  │  :6333    │    │  (mcp-proxy :7020)   │   │
│  │  :6334    │    │  spawns per-server   │   │
│  └────▲─────┘    │  mcp-server-qdrant   │   │
│       │          └──────────────────────┘   │
│       │                                     │
│  ┌────┴─────────────┐  ┌────────────────┐   │
│  │ obsidian-indexer  │  │  repo-indexer   │   │
│  │ (profile:obsidian)│  │ (profile:repos) │   │
│  │ CPU, on-demand    │  │ GPU, on-demand  │   │
│  └──────────────────┘  └────────────────┘   │
└─────────────────────────────────────────────┘
```

- `qdrant` + `qdrant-mcp`: always running (`restart: unless-stopped`)
- `obsidian-indexer` + `repo-indexer`: run-once containers via `run.sh`
- Shared volumes: `qdrant-data` (persistent storage), `fastembed-cache` (model cache)

## Container Details

| Container | Image | Size | Notes |
|---|---|---|---|
| `qdrant` | `qdrant/qdrant:latest` | ~100MB | Vector database |
| `qdrant-mcp` | Custom (`python:3.12-slim` + mcp-proxy + mcp-server-qdrant) | ~500MB | SSE multiplexer |
| `obsidian-indexer` | Custom (`python:3.12-slim` + fastembed) | ~614MB | CPU embedding |
| `repo-indexer` | Custom (`nvidia/cuda:12.6.3` + fastembed-gpu) | ~6.5GB | GPU embedding |

## Ports

| Port | Service | Protocol |
|---|---|---|
| 6333 | Qdrant HTTP API | REST |
| 6334 | Qdrant gRPC | gRPC |
| 7020 | mcp-proxy SSE | SSE |

## Embedding Model

All components use `sentence-transformers/all-MiniLM-L6-v2`:
- 384 dimensions
- Cosine distance
- Named vector: `fast-all-minilm-l6-v2`
- Model cached in `fastembed-cache` Docker volume

The embedding model and vector name must match across `servers.json`, `indexer.yaml`, and the indexer Python scripts. Do not change one without updating all.
