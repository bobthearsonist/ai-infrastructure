# flair-mcp

Flair smart vents and schedules for mcpx, from the [bobthearsonist/flair-mcp](https://github.com/bobthearsonist/flair-mcp)
fork (schedule tools, stdio mode and write safeguards on top of
[masltov-creations/flair-mcp](https://github.com/masltov-creations/flair-mcp)).

| | |
|---|---|
| Container | `flair-mcp` on `ai-shared`, no published ports |
| mcpx URL | `http://flair-mcp:7018/servers/flair/mcp`, streamable HTTP, stateless (server name `flair`) |
| Tool groups | `flair-read`, `flair-write` in `mcps/mcpx/app.yaml` |
| Image | `flair-mcp:local`, built locally from the commit pinned in the `Dockerfile` |

The server runs in stdio mode behind `mcp-proxy`, in its own container like `mcps/paperless`,
so the shared stdio-proxy never sees the Flair credential. It follows the backend pattern in
`mcps/mcpx/readme.md`: served `--stateless` over streamable HTTP, so either side can restart
without stranding the other.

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
```

mcpx needs a restart only after a change to its own config (`mcp.json`, `app.yaml`); recreating
this container needs none, because the server is stateless.

### Updates (Renovate)

`renovate.json` at the repo root covers this folder only. Renovate watches three pins in the
`Dockerfile` and opens pull requests; nothing is built or deployed until you rebuild by hand.

| Pin | How it is tracked | PR |
|---|---|---|
| `FLAIR_MCP_COMMIT` | `git-refs` on the branch named in the `# renovate:` comment above it | Only after you tick it on the dependency dashboard. Review the fork diff first: this code runs with the Flair credential |
| `ghcr.io/sparfenyuk/mcp-proxy:<tag>@sha256:` | Docker tag and digest | Minor, patch and digest updates directly; majors need dashboard approval |
| `node:24-alpine@sha256:` (build stage) | Docker digest | Digest updates directly; Node majors need dashboard approval |

After merging, rebuild with `docker compose up -d --build`.

When the fork's changes are merged upstream (masltov-creations/flair-mcp#16), point both
`FLAIR_MCP_REPO` and the comment's `packageName` at `https://github.com/masltov-creations/flair-mcp`
with `branch=main`, and pin that repository's merge commit.

## Check it

A stateless server answers `tools/list` without an `initialize`; the container's healthcheck runs
the same request:

```bash
docker exec flair-mcp wget -qO- --header='Content-Type: application/json' \
  --header='Accept: application/json, text/event-stream' \
  --post-data='{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}' \
  http://127.0.0.1:7018/servers/flair/mcp
```
