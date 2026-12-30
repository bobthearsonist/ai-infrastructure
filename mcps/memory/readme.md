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

- Overlapping writes wait in line, and each one rewrites the whole file. On a slow bind mount, 20 at
  once can take about a minute. A client can time out although its write was saved, so check before
  repeating it.
- If the container is killed during a write, the lock stays behind. The next write waits up to 30
  seconds, then clears it. If `memory.jsonl.lock.break` was left too, one write can fail after that
  wait before writes recover.
- A kill can also leave `.tmp` files, and on a Windows bind mount `memory.jsonl.lock.*.stale` files.
  Both are safe to delete once no write is running.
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

To deploy, merge the change and pull it into the checkout that the container is built from.
Otherwise the build silently uses the old source. Then tag the running image so that it can be
restored, recreate the container and restart the gateway. Memory is down for about 13 seconds, and
mcpx doesn't reconnect to a restarted SSE backend by itself.

```bash
git pull --ff-only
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
