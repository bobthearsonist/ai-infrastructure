# Memory MCP

Persistent memory storage for conversations and context.

## Source

- Package: `@modelcontextprotocol/server-memory`, unmodified, pinned in the `Dockerfile`
- Repository: https://github.com/modelcontextprotocol/servers

## Architecture

**Dedicated stateful container** — one shared instance for all gateway stacks.

- Transport: stdio → SSE via `mcp-proxy` wrapper
- Port: `7040`
- SSE endpoint: `/servers/memory/sse`
- Data: `/data/memory/memory.jsonl` (bind-mounted from `MEMORY_DIR` in `.env`)

## Usage

Both gateway stacks (mcpx, agentgateway) reference this container by its name
`memory_mcp` on the shared `ai-shared` Docker network.

## Overlapping writes

Every write tool reads the whole file, changes it and saves it back. A gateway sends all its
clients' calls through one session without waiting for each to finish, so the server has to take
writes one at a time. The pinned release queues them, holds `memory.jsonl.lock` while it writes,
and replaces the file in one step.

- If the container is killed during a write, the lock stays behind. The next write waits up to 30
  seconds, then clears it. On a Windows bind mount this can leave a `memory.jsonl.lock.*.stale`
  file, which is safe to delete.
- `create_relations` and `add_observations` refuse the whole call if an entity it names doesn't exist.
- `create_entities` skips a name that already exists and lists it under `skipped`. Use
  `add_observations` to extend an entity.

## Changing the version

Test the new image first. The test runs in its own container with no volume mounted, so it can't
reach the real store, and takes about 15 seconds:

```bash
docker build -t memory-mcp-test .
docker run --rm -i --entrypoint /app/.venv/bin/python memory-mcp-test - < tests/test_overlapping_writes.py
docker image rm memory-mcp-test
```

In Git Bash, set `MSYS_NO_PATHCONV=1` for the `docker run`.

To deploy, tag the running image so that it can be restored, then recreate the container and
restart the gateway. mcpx doesn't reconnect to a restarted SSE backend by itself.

```bash
docker tag memory-memory-mcp:latest memory-memory-mcp:rollback
docker compose build
docker compose up -d
docker restart mcpx
```

To roll back, point the tag at the old image instead of rebuilding:

```bash
docker tag memory-memory-mcp:rollback memory-memory-mcp:latest
docker compose up -d --no-build
docker restart mcpx
```

Recreating the container deletes its log.
