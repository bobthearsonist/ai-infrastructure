# fantastical

Fantastical calendar MCP, exposed to the Dockerized gateways (agentgateway, mcpx)
via a **host** bridge on `127.0.0.1:7013` (stateless streamable HTTP).

## Server: Flexibits' official helper

The stdio server is **FantasticalMCP**, the helper Flexibits ships inside the app at
`/Applications/Fantastical.app/Contents/Helpers/FantasticalMCP.app`. It is the same
server the Fantastical Claude Desktop extension runs, and it updates with the app.

Tools (Fantastical 4.2.4): `queryCalendars`, `queryCalendarSets`,
`queryCalendarItems`, `findAvailableTimes`, `createCalendarItem`,
`modifyCalendarItem`, `deleteCalendarItem`. They cover events and tasks, return ISO
8601 dates and stable item IDs, and carry `readOnlyHint` / `destructiveHint`
annotations.

### Why not `mcp-fantastical`

This bridge previously ran [`mcp-fantastical`](https://github.com/aplaceforallmystuff/mcp-fantastical),
a community server that drives Fantastical through AppleScript and EventKit. It was
replaced because:

- it only sees calendars macOS knows about, so Fantastical-only calendars (Openings,
  Proposals) and tasks were missing;
- output was locale strings, with event address lines misparsed as extra calendars
  and empty locations returned as `missing value`;
- it could read and create but not modify or delete;
- it ran unpinned from npm (`npx -y mcp-fantastical`).

Known helper quirks:

- It accepts `initialize` once per process and answers a second one with `-32600
  Server is already initialized`. A bridge must therefore initialize it once and
  answer each client's `initialize` itself, which mcp-proxy does.
- On start it logs `MCP host identity unresolved: pid N has no valid code
  signature` because its parent is unsigned. It is info-level; calls still work.
- Run from a plain terminal shell it can go silent. Launched by launchd or Claude
  Desktop it works.

## Why it runs on the host

The helper talks to the running **Fantastical.app** and needs macOS **TCC**
(calendar access) granted in your logged-in GUI session, so it **cannot run in a
container**: Docker on macOS is a Linux VM with no Apple Events, GUI session or
`Fantastical.app`. It runs as a per-user LaunchAgent instead, like
`mcps/amazon-orders`.

```
agentgateway / mcpx  (Linux VM containers)
        │   http://host.docker.internal:7013/servers/fantastical/mcp
        ▼
macOS host 127.0.0.1:7013
        ▼
   mcp-proxy (launchd LaunchAgent, stateless streamable HTTP)
        └─ FantasticalMCP (helper inside Fantastical.app) ──► Fantastical.app
```

## Bridge: mcp-proxy, stateless

The bridge is [`sparfenyuk/mcp-proxy`](https://github.com/sparfenyuk/mcp-proxy),
the proxy every containerized backend here already uses, run on the host through
`uvx` and pinned to 0.15.2. It follows the backend pattern in
[mcps/mcpx/readme.md](../mcpx/readme.md#backend-pattern):

- **It speaks MCP to the helper itself.** It starts the helper once, initializes
  it once, and answers each gateway's `initialize` on its own, so a gateway
  restart or reconnect never reaches the helper.
- **`--stateless`**: no MCP session lives in the bridge, so a bridge restart does
  not leave a gateway holding a dead session.
- **If the helper exits, mcp-proxy exits** and launchd's KeepAlive restarts both
  within seconds.
- **Bound to `127.0.0.1`.** Docker Desktop still reaches it as
  `host.docker.internal`, which is listed with `--allowed-host`.

Command (in the plist):

```
uvx mcp-proxy@0.15.2 --host 127.0.0.1 --port 7013 --stateless \
  --allowed-host host.docker.internal --allowed-host host.docker.internal:7013 \
  --named-server-config <repo>/mcps/fantastical/servers.json
```

## Failure history

Until 2026-12, the bridge was `supergateway` 3.3.0. It forwards each client's
JSON-RPC to a pool of helper processes and returns a helper to the pool when a
client disconnects, still initialized. The next client's `initialize` then failed
with `Server is already initialized`, and every retry reached the same helper.
Any gateway restart triggered it: mcpx could not reach Fantastical from
2026-11-28 to 2026-12-12, while `/healthz` and the old `manage.sh test` (which
only checked that the SSE stream opened) kept passing. Its pool also leaked a slot
on every error-path disconnect and deadlocked once full (2026-09).

The switch to mcp-proxy was tested on 2026-12-13 on a spare port under launchd:
repeated new sessions, one session held across a bridge restart, a killed helper,
and the official TypeScript SDK client from a container through
`host.docker.internal`. All answered; `tools/call` worked with mcp-proxy's Python
process as the helper's parent.

## Install (one time)

```bash
./manage.sh install     # render the plist template into ~/Library/LaunchAgents
./manage.sh start       # launchctl bootstrap
./manage.sh test        # tools/list through the bridge -> OK :7013 (7 tools)
```

If macOS shows a calendar access prompt on the first tool call, allow it (GUI, can't
be scripted).

Requires **Fantastical** installed (the helper ships with it) and **uv**
(`brew install uv`) for `uvx`. The first start downloads mcp-proxy into uv's cache.

## Manage (launchd ≈ docker compose)

| Intent | This | Compose analogue |
|--------|------|------------------|
| start  | `./manage.sh start`   | `compose up -d` |
| stop   | `./manage.sh stop`    | `compose down` |
| restart| `./manage.sh restart` | `compose restart` |
| apply a plist change | `./manage.sh reload` | `compose up -d` |
| status | `./manage.sh status`  | `docker ps` |
| health | `./manage.sh test`    | healthcheck |
| logs   | `./manage.sh logs`    | `docker logs` |

`test` sends one `tools/list` and passes only if the helper answers. It needs no
client library, so the same `curl` works for any stateless backend.

Logs: `~/Library/Logs/fantastical-mcp.{out,err}.log`.

## Gateway wiring

- **agentgateway**: `gateways/agentgateway/config.yaml`, `mcp:` target
  `fantastical` → `http://host.docker.internal:7013/servers/fantastical/mcp`. No
  per-tool filtering at this layer (enforce at the client permission layer).
- **mcpx**: `mcps/mcpx/mcp.json` (`type: streamable-http`, same URL) +
  `mcps/mcpx/app.yaml` (`calendar` toolGroup).

A bridge restart needs no gateway restart. A gateway config change needs that
gateway restarted.

## Calendar writes

The helper exposes `createCalendarItem`, `modifyCalendarItem` and
`deleteCalendarItem`, not just reads. At the client permission layer (see
`~/ai/.rulesync/permissions.jsonc`), reads and create auto-approve, since a wrong new item is
cheap to fix, while modify and delete are gated to `ask`.
