# flair-mcp

Flair smart vents and schedules for mcpx, from the [bobthearsonist/flair-mcp](https://github.com/bobthearsonist/flair-mcp)
fork (schedule tools, stdio mode and write safeguards on top of
[masltov-creations/flair-mcp](https://github.com/masltov-creations/flair-mcp)).

| | |
|---|---|
| Container | `flair-mcp` on `ai-shared`, no published ports |
| mcpx URL | `http://flair-mcp:7018/servers/flair/sse` (server name `flair`) |
| Tool groups | `flair-read`, `flair-write` in `mcps/mcpx/app.yaml` |
| Image | `flair-mcp:<commit>`, built locally from the commit pinned in the `Dockerfile` |

The server runs in stdio mode behind `mcp-proxy`, in its own container like `mcps/paperless`,
so the shared stdio-proxy never sees the Flair credential.

## What agents can do

- **Read:** structures, rooms, vents, pucks, room temperatures, schedules and their events
  (times, day names, set point in °C and °F, mode, rooms).
- **Write:** switch the active schedule; create, change or delete schedule events; set a vent's
  percent open and confirm it moved. Every write tool except the vent one takes `dry_run`.

The server runs with `WRITE_TOOLS_ENABLED=true`. Its generic `update_resource_attributes` and
`create_resource` tools are limited by the server to device and schedule types, and mcpx does not
expose them at all; `app.yaml` lists every tool explicitly.

Flair's API needs internet access; nothing here is local to the house. Home Assistant has its own
Flair integration and is the place for automations; this backend is for agents.

## Credential

An OAuth2 client-credentials pair from the Flair app (Account Settings → Developer Settings).
Source of truth: the Keeper `flair` record, hidden fields `OAuth Client ID` and
`OAuth Client Secret`. The container reads two files, which are gitignored:

```
secrets/flair_client_id
secrets/flair_client_secret
```

Write them from Keeper without printing the values, for example:

```bash
mkdir -p -m 700 secrets
keeper get <flair record UID> --format json | python3 -I -c '
import json, os, sys
r = json.load(sys.stdin)
f = {x.get("label"): x["value"][0] for x in r.get("fields", []) + r.get("custom", []) if x.get("value")}
for name, label in (("flair_client_id", "OAuth Client ID"), ("flair_client_secret", "OAuth Client Secret")):
    fd = os.open(f"secrets/{name}", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.write(fd, f[label].encode()); os.close(fd)
print("written")'
```

Flair limits token creation to about 50 a day. The server caches its token, so this only matters
if the container restarts in a loop.

## Run and update

```bash
docker compose up -d --build        # start or rebuild
docker restart mcpx                 # after the first start, so mcpx connects (see mcps/mcpx/readme.md)
```

To move to a newer fork commit, review the diff, change `FLAIR_MCP_COMMIT` in the `Dockerfile`
and the `image:` tag in `docker-compose.yml`, then rebuild. Restarting this container orphans
mcpx's SSE session to it; restart mcpx afterwards.

## Check it

```bash
docker exec -i flair-mcp python - <<'EOF'
import asyncio
from mcp import ClientSession
from mcp.client.sse import sse_client
async def main():
    async with sse_client("http://127.0.0.1:7018/servers/flair/sse") as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            print(len((await s.list_tools()).tools), "tools")
asyncio.run(main())
EOF
```
