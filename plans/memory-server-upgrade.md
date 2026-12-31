# Memory server upgrade on every machine

Goal: every machine that runs the memory server in `mcps/memory` gets server-memory 2.2.4, which is
already on main ([Stop losing writes when calls overlap](https://github.com/bobthearsonist/ai-infrastructure/pull/60)).
The old one loses writes that it confirmed: 67 of 141 in a test with overlapping calls, where 2.2.4 kept
all 280.

```mermaid
%%{init: {"theme": "neutral"}}%%
graph TB
  agents["Agent sessions"]:::outside
  gateway["Gateway, such as mcpx"]:::outside
  server["Memory server<br/>container memory_mcp<br/>[CHANGED]<br/>2.2.4, queues its writes"]:::changed
  patches["Two local patches<br/>[REMOVED]<br/>safe save, duplicate hint"]:::removed
  store[("memory.jsonl<br/>same file, same format")]:::outside
  agents -->|"memory tools"| gateway
  gateway -->|"overlapping calls,<br/>one session"| server
  patches -.->|"[REMOVED]<br/>built into the image"| server
  server -->|"one write at a time"| store
  classDef outside fill:#f3f5f7,stroke:#8a949e,color:#22272c
  classDef changed fill:#fff0d9,stroke:#c77700,stroke-width:3px,color:#3d2600
  classDef removed fill:#fde4e2,stroke:#c62828,stroke-dasharray:2 4,color:#4a0f0b
  linkStyle 2 stroke:#c62828,stroke-width:3px,stroke-dasharray:2 4
  linkStyle 3 stroke:#c77700,stroke-width:3px
```

*D1. What changes on a machine. Amber is changed, grey stays and red goes away.*

```mermaid
%%{init: {"theme": "neutral"}}%%
sequenceDiagram
  autonumber
  participant A as Agent A
  participant B as Agent B
  participant S as Memory server
  participant F as memory.jsonl
  rect rgb(255, 240, 217)
    Note over A,F: Today
    A->>S: write 1
    B->>S: write 2
    S->>F: read for both
    S->>F: save with write 1
    S->>F: save with write 2 only
    S-->>A: confirmed, but lost
  end
  rect rgb(227, 244, 231)
    Note over A,F: After
    A->>S: write 1
    B->>S: write 2, waits in line
    S->>F: read, then save write 1
    S->>F: read, then save write 2
    S-->>A: confirmed and kept
  end
```

*D2. Two agents write at the same moment, today in amber and after in green.*

## Requirements

1. No entry is lost: the new server reads as many entities, observations and relations as the old one did.
2. Nothing writes between the copy and the check, so the gateway is stopped for that time.
3. The old image stays on the machine until the check has passed.

Out of scope: restoring writes that were lost earlier. The saved log is the only place that still has them.

## Which machines

```bash
docker exec memory_mcp npm ls -g --depth=0
```

| It prints | Do this |
|---|---|
| `server-memory@2026.7.4`, or another 2026 version | Upgrade, as below |
| `server-memory@2.2.4` or a later 2.x | Nothing, it is done |
| `No such container` | Nothing, this machine doesn't run the server |
| `is not running` | Start it with `docker start memory_mcp` and ask again |

Don't compare the numbers: 2.2.4 is newer than 2026.7.4, because the package dropped date-based versions.

## Steps

- [x] The first machine.
- [ ] Every other machine that runs the server from a checkout with `docker compose`: upgrade it as below.
      *See it work:* part 3 passes.

A machine that doesn't run the server has nothing to do. Delete this file in the change that ticks the
last machine; the owner knows which ones are left.

## Upgrade a machine

Run everything in Bash, which on Windows is Git Bash. `MSYS_NO_PATHCONV=1` is for Git Bash and does no harm
elsewhere. The [readme](../mcps/memory/readme.md#changing-the-version) explains the build, test and rollback
commands. If the machine uses agentgateway, put `agentgateway` wherever a command says `mcpx`.

### 1. Prepare, with nothing interrupted

Go to the folder that the container was built from, and pull before you build. Otherwise the build silently
uses the old source.

```bash
cd "$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' memory_mcp)"
git branch --show-current                  # must print main
git pull --ff-only
grep SERVER_MEMORY_VERSION= Dockerfile     # must show 2.2.4 or later
```

If git refuses to pull because of local changes, sort those out first.

Test the new image in a container of its own. The last line must be `PASS`.

```bash
docker build -t memory-mcp-test .
MSYS_NO_PATHCONV=1 docker run --rm -i --entrypoint /app/.venv/bin/python memory-mcp-test - < tests/test_overlapping_writes.py
docker image rm memory-mcp-test
```

Keep the running image for a rollback, then build. Run the first line only once: after the build, `latest`
is the new image.

```bash
docker tag memory-memory-mcp:latest memory-memory-mcp:rollback
docker compose build
```

The pull may have brought changes for mcpx too. Compare these two dates:

```bash
docker inspect -f '{{.Created}}' mcpx
git log -1 --format=%ci -- ../mcpx/docker-compose.yml
```

If the second one is later, a restarted mcpx can fail on its new files. Update it first, as its
[operational notes](../mcps/mcpx/readme.md#operational-notes) say.

Save this script, which only reads. It counts what the server itself returns.

```bash
mkdir -p ~/memory-upgrade
cat > ~/memory-upgrade/count.py <<'EOF'
import asyncio, json
from mcp import ClientSession
from mcp.client.sse import sse_client

async def main():
    async with sse_client("http://127.0.0.1:7040/servers/memory/sse") as streams:
        async with ClientSession(*streams) as session:
            await session.initialize()
            graph = json.loads((await session.call_tool("read_graph", {})).content[0].text)
            facts = sum(len(e["observations"]) for e in graph["entities"])
            print(len(graph["entities"]), "entities,", facts, "observations,", len(graph["relations"]), "relations")

asyncio.run(main())
EOF
```

### 2. Switch

Tell the other agent sessions on the machine first. All their shared tools are gone from the first command to
the last, not only memory.

Stop the gateway and copy the store. `~/memory-upgrade` must be outside the folder that `MEMORY_DIR` names.
Save the log now if you may want to look for lost writes: it holds the content of every call, and recreating
the container deletes it. Keep the copy and the log on the machine, because both hold what agents remembered.

```bash
docker stop mcpx
MSYS_NO_PATHCONV=1 docker exec memory_mcp cat /data/memory/memory.jsonl > ~/memory-upgrade/memory.jsonl
docker logs memory_mcp > ~/memory-upgrade/memory_mcp.log 2>&1
MSYS_NO_PATHCONV=1 docker exec -i memory_mcp /app/.venv/bin/python - < ~/memory-upgrade/count.py
```

Nothing can write now, so these are also the counts of the copy. Recreate the container and count again:

```bash
docker compose up -d --wait
docker exec memory_mcp npm ls -g --depth=0
MSYS_NO_PATHCONV=1 docker exec -i memory_mcp /app/.venv/bin/python - < ~/memory-upgrade/count.py
```

It must show 2.2.4 or later and the same three counts. If not, go to part 4. Otherwise start the gateway:

```bash
docker start mcpx
```

### 3. Check through the gateway

In an agent session that uses the gateway, call the memory tools. If they are missing, reconnect the
session's MCP connection.

1. `create_entities` with one entity: name `upgrade-check`, type `tool`, observation `temporary`.
2. `open_nodes` with `upgrade-check` returns it.
3. `create_relations` from `upgrade-check` to `no-such-entity` fails with `Entity with name no-such-entity not
   found`. The old server accepted this.
4. `delete_entities` with `upgrade-check`, and `open_nodes` returns nothing.

When all four pass, remove what the upgrade left behind. Keep the log if you still want to look for lost
writes.

```bash
docker image rm memory-memory-mcp:rollback
rm -r ~/memory-upgrade
```

### 4. Roll back, only if a check fails

In the same `mcps/memory` folder:

```bash
docker tag memory-memory-mcp:rollback memory-memory-mcp:latest
docker compose up -d --no-build
docker restart mcpx
```

Don't rebuild the old source instead: its base image wasn't pinned, so the result would differ. Leave
`memory.jsonl` as it is, because the old server reads what the new one wrote. Put the copy back only if the
file is damaged, since that drops every write made after it.

## What agents will notice

- `create_relations` refuses the whole call if an entity it names doesn't exist, as `add_observations`
  already did. Create the entity first.
- The hint that a new entity "resembles an existing entity" is gone, so search before you create one. A name
  that matches exactly is still skipped and reported.
