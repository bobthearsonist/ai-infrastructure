# fantastical

Fantastical calendar MCP, exposed to the Dockerized gateways (agentgateway, mcpx)
via a **host** SSE bridge on port **7013**.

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

Tested under this exact LaunchAgent + supergateway 3.3.0 setup before the switch:
`initialize`, `tools/list` and real `queryCalendars` / `queryCalendarItems` calls
all answered. Known quirks:

- On start the helper logs `MCP host identity unresolved: pid N has no valid code
  signature`, because Homebrew node is unsigned. It is info-level; calls still work.
- The first tool call on a freshly started helper was seen to stall once; later
  calls answered in 1-2 s.
- Run from a plain terminal shell or through a wrapper script, the helper can go
  silent. Launched by launchd or Claude Desktop it works.
- Its parent process matters. Spawned by node (supergateway, or the node shim
  below) every call answers. Spawned directly by Python (mcp-proxy, tested
  2026-12-13 under launchd) it answers `initialize` and `tools/list`, but
  `tools/call` never returns.
- It answers requests on a session that never sent `initialize`, and rejects a
  second `initialize` on the same process with `-32600 Server is already
  initialized`.

## Why this one is different from every other MCP here

The helper talks to the running **Fantastical.app** and needs macOS **TCC**
(calendar access) granted in your logged-in GUI session.

That means it **cannot run in a container**. Docker on macOS is a Linux VM — no
Apple Events, no GUI session, no `Fantastical.app`. Network
reach-back (`host.docker.internal`) only shares the *network*, not Apple Events,
so there is no "let the container see the host" trick that helps. The work must
execute in macOS userland, in the Aqua session.

So this is the only MCP in the repo that runs as a **native host process** under
`launchd`, not as a container.

```
agentgateway / mcpx  (Linux VM containers)
        │   backend URL: http://host.docker.internal:7013/sse
        ▼
host.docker.internal ──► macOS host :7013
        ▼
   supergateway (launchd LaunchAgent), pool of up to 8 children
        └─ helper-per-session.mjs (node shim, one per pool child)
             └─ FantasticalMCP (helper inside Fantastical.app) ──► Fantastical.app
```

## Bridge: supergateway + helper-per-session shim

[`supergateway`](https://github.com/supercorp-ai/supergateway) runs through the
`npx` already on the host. It does **not** exit when its stdio child dies, and
`/healthz` always returns ok. Pinned to 3.3.0 with a pool of 8; the plist
comments explain why. Use `manage.sh test`, which runs `initialize` +
`tools/list` over SSE, not `/healthz`.

The pool child is `helper-per-session.mjs`, a small node shim that restarts the
helper whenever a second `initialize` arrives, so a pool child that supergateway
reuses behaves like a new one. Without it, an mcpx restart takes the backend down
(see "Failure history").

Command (baked into the plist):

```
npx -y supergateway@3.3.0 \
  --stdio "/opt/homebrew/bin/node <repo>/mcps/fantastical/helper-per-session.mjs \
           /Applications/Fantastical.app/Contents/Helpers/FantasticalMCP.app/Contents/MacOS/FantasticalMCP" \
  --port 7013 --baseUrl http://host.docker.internal:7013 --healthEndpoint /healthz \
  --minConcurrency 1 --maxConcurrency 8
```

The plist points at the shim in the main checkout
(`~/Repositories/ai-infrastructure`), the same checkout the LaunchAgents symlink
points at.

### Why not mcp-proxy

The rest of the repo uses `sparfenyuk/mcp-proxy`, and it now runs on the host
(`uvx` is installed). It was tried on 2026-12-13 (0.15.2, on a spare port under
launchd) and rejected for two reasons:

- The helper's `tools/call` hangs when Python is its parent. Putting a node
  pass-through between them fixes that.
- mcp-proxy keeps one helper and answers each client's `initialize` itself, so
  an mcpx restart is harmless. But after a **bridge** restart, mcpx's SSE client
  reconnects the stream without re-initializing, and mcp-proxy's Python SDK
  server rejects every request except `ping` on that session with `-32602`.
  Pings keep passing, so mcpx never replaces the session. Reproduced with the
  official TypeScript SDK client from a container.

mcp-proxy in `--stateless` streamable HTTP mode would avoid both session
problems, but it needs `type: streamable-http` and a new URL in
`mcps/mcpx/mcp.json` and in agentgateway, plus a gateway restart.

SSE is served at `/sse`; the message endpoint is advertised as a relative path,
so the container→host hop resolves correctly without depending on `--baseUrl`.

## Install (one time)

```bash
./manage.sh install     # symlink plist into ~/Library/LaunchAgents
./manage.sh start       # launchctl bootstrap
./manage.sh test        # initialize + tools/list -> OK :7013 (initialize + tools/list: 7 tools)
```

If macOS shows a calendar access prompt on the first tool call, allow it (GUI, can't
be scripted).

Requires **Fantastical** installed (the helper ships with it) and **Node 18+**
(Homebrew node runs supergateway).

## Manage (launchd ≈ docker compose)

| Intent | This | Compose analogue |
|--------|------|------------------|
| start  | `./manage.sh start`   | `compose up -d` |
| stop   | `./manage.sh stop`    | `compose down` |
| restart| `./manage.sh restart` | `compose restart` |
| apply a plist edit | `./manage.sh reload` | `compose up -d` |
| status | `./manage.sh status`  | `docker ps` + healthcheck |
| liveness | `./manage.sh test`  | a real healthcheck |
| logs   | `./manage.sh logs`    | `docker logs` |

`restart` (`launchctl kickstart -k`) restarts the job with the plist launchd
already loaded; after pulling a change to the plist, use `reload`.

Logs: `~/Library/Logs/fantastical-mcp.{out,err}.log`. Session traffic, including
`Server is already initialized` errors, is in the `.out.log`. That log has no
timestamps; match it against `docker logs mcpx`.

## Failure history

### mcpx restart left fantastical down (fixed 2026-12-13)

Symptom: after `docker restart mcpx`, mcpx logged `Failed to initiate client`
for `fantastical` with `MCP error -32600: Invalid Request: Server is already
initialized`, retried with backoff (2 s, 4 s, … capped at 10 min) and kept
failing until `./manage.sh restart`. mcpx never gives up, so the backend just
stays down: its log shows these failures every 10 minutes from 2026-11-28 until
a reconnect on 2026-12-12. `./manage.sh test` passed the whole time, because
it only checked for `event: endpoint`.

Cause, in supergateway 3.3.0 `dist/gateways/stdioToSse.js` and
`dist/lib/stdioProcessPool.js`:

1. Every SSE connection takes a child with `pool.acquire()`, preferring an
   idle one.
2. On disconnect, `req.on('close')` calls `pool.release(child)`, which puts the
   **still running, still initialized** child back on the idle list. This is
   the normal close path (the log shows `Client disconnected`), not only an
   aborted connection.
3. The next SSE session gets that child and forwards its `initialize`. The
   helper allows one `initialize` per process and answers `-32600`.
4. Closing the failed session releases the same child again, so every retry
   lands on it.

Reproduced without touching mcpx: three sequential SSE sessions to `:7013`, each
`initialize` then close. Session 1 OK, sessions 2 and 3 `Server is already
initialized`. The same with the TypeScript SDK client from a container:
4 of 4 connects failed on the unfixed bridge, 4 of 4 passed with the shim.

Fix: `helper-per-session.mjs` restarts the helper when a second `initialize`
arrives. Verified on a spare port with the shim config: repeated
initialize/disconnect cycles (clean close and TCP reset), two concurrent
sessions with tool calls, repeated `manage.sh test`, and a long-lived TS SDK
client across a `kickstart -k` of the bridge (one failed request during the
restart, then normal).

Recovery if it happens anyway: `./manage.sh restart`. mcpx reconnects at its
next retry, at most 10 minutes later; there is no need to restart mcpx.

### Bridge restart

Restarting this agent while mcpx is connected recovers by itself: mcpx's SSE
client reconnects the stream to the new process without re-initializing, and
the helper answers requests on a session that never sent `initialize`. Tested
2026-12-13 with mcpx connected: a tool call through mcpx worked right after
`./manage.sh restart`, with no mcpx restart.

### Child pool exhaustion (mitigated 2026-09-19)

3.3.0 leaks a pool slot on error-path disconnects and deadlocks once all slots
are taken; `/healthz` still says ok. The pool of 8 buys weeks. `manage.sh test`
reports it as no `event: endpoint`. The plist comments have the details.

## Gateway wiring

- **agentgateway** — `gateways/agentgateway/config.yaml`: SSE target
  `fantastical` → `http://host.docker.internal:7013/sse`. No per-tool filtering
  at this layer (enforce at the client permission layer).
- **mcpx** — `mcps/mcpx/mcp.json` (SSE server) + `mcps/mcpx/app.yaml`
  (`calendar` toolGroup, granted to consumers). Per mcpx's permissions gate, a
  backend is hidden unless it is in an allowed toolGroup.

After editing either gateway's config, restart that gateway's container.

## Calendar writes

The helper exposes `createCalendarItem`, `modifyCalendarItem` and
`deleteCalendarItem`, not just reads. At the client permission layer (see
`permissions.yaml`), reads and create auto-approve, since a wrong new item is
cheap to fix, while modify and delete are gated to `ask`.
