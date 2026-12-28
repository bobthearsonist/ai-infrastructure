# MCPX

MCP gateway by [Lunar.dev](https://docs.lunar.dev/mcpx/architecture). Single entrypoint for multiple MCP backends; `mcp.json` controls what mcpx **connects to**, `app.yaml` controls what it **exposes** per consumer.

📖 [Lunar docs](https://docs.lunar.dev/) · [Architecture](https://docs.lunar.dev/mcpx/architecture) · [Changelog](https://github.com/TheLunarCompany/lunar/blob/main/mcpx/CHANGELOG.md)

## Status

Image: `us-central1-docker.pkg.dev/prj-common-442813/mcpx/mcpx:latest` (0.4.x line; identity mode `personal`). Surfaces 136 tools across 10 backends as of last verification.

## Endpoints

| Use                  | HTTP                         | HTTPS                       |
| -------------------- | ---------------------------- | --------------------------- |
| MCP (SSE + HTTP)     | `127.0.0.1:9000/{sse,mcp}`   | `localhost:9443/{sse,mcp}`  |
| Control Plane UI     | `127.0.0.1:15173/dashboard` (off by default, see Security) | not supported |
| Metrics (Prometheus) | `127.0.0.1:3100`             | —                           |

Everything is bound to `127.0.0.1`. The API on 9000/9443 requires the key. Metrics and the static UI files don't. The dashboard is on 15173, not mcpx's default 5173, because 5173 is Vite's default dev port. The HTTPS UI on 5443 can't work: its Origin isn't allowed.

## Connecting a client

A client connects to the MCP endpoint above over streamable HTTP and sends two headers:
- `x-lunar-consumer-tag` names its consumer in `app.yaml`, which decides the tools it sees.
- `x-lunar-api-key` carries the key (see Security below).

Each client's entry, every copy of the key and [troubleshooting](../../clients/readme.md#troubleshooting-a-client) are in [clients/](../../clients/readme.md).

Use `127.0.0.1`, not `localhost`: on Windows with WSL, `localhost` resolves to `::1` first, where `wslrelay` holds `:9000` and resets the connection.

## Backends (mcp.json)

| Server                | Group              | Transport         | URL / Source                                                  |
| --------------------- | ------------------ | ----------------- | ------------------------------------------------------------- |
| sequential-thinking   | core               | stdio (local npx) | spawned by mcpx                                               |
| memory                | core               | SSE               | `memory-mcp:7040/servers/memory/sse`                          |
| context7              | coding             | streamable-http   | `host.docker.internal:7008/mcp`                               |
| qdrant-notes-work     | knowledge-notes-work  | SSE               | `host.docker.internal:7020/servers/qdrant-notes-work/sse`     |
| qdrant-code-work      | knowledge-code-work   | SSE               | `host.docker.internal:7020/servers/qdrant-code-work/sse`      |
| qdrant-code-public    | knowledge-code-public | SSE               | `host.docker.internal:7020/servers/qdrant-code-public/sse`    |
| qdrant-notes-personal | knowledge-notes-personal | SSE               | `host.docker.internal:7020/servers/qdrant-notes-personal/sse` |
| hass-mcp              | homelab            | SSE               | `mcpx-stdio-proxy:7030/servers/hass-mcp/sse` (uvx via proxy)  |
| photoshop             | creative           | SSE               | `mcpx-stdio-proxy:7030/servers/photoshop/sse` (uvx via proxy) |
| playwright            | browser            | SSE               | `host.docker.internal:7007/sse` (not on ai-shared; see Security) |
| playwright-personal   | browser-personal   | SSE               | `host.docker.internal:7016/sse` (sidecar in `mcps/neko`)      |
| downloads-personal    | browser-personal   | streamable-http (stateless) | `host.docker.internal:7021/mcp` (files the neko browser downloads) |
| playwright-chrome     | browser-chrome     | SSE               | `host.docker.internal:7017/sse` (host bridge, not a container) |
| monarch-money         | personal-finance   | SSE               | `monarch-money-mcp:7012/servers/monarch-money/sse`            |
| fantastical           | calendar           | streamable-http (stateless) | `host.docker.internal:7013/servers/fantastical/mcp` (host bridge, not a container) |
| amazon-orders         | personal-finance   | SSE               | `host.docker.internal:7014/sse` (host bridge, not a container) |
| paperless             | paperless-read     | SSE               | `paperless-mcp:7015/servers/paperless/sse`                    |
| flair                 | flair-read, flair-write | streamable-http (stateless) | `flair-mcp:7018/servers/flair/mcp` (see `mcps/flair-mcp`) |
| slack                 | slack-agent-comms  | streamable-http (stateless) | `slack-mcp:7019/servers/slack/mcp` (see `mcps/slack-mcp`) |
| slack-admin           | slack-agent-comms  | streamable-http (stateless) | `slack-mcp:7019/servers/slack-admin/mcp` (same container) |
| shopping              | shopping           | streamable-http (stateless) | `host.docker.internal:7022/mcp` (not on ai-shared; see `mcps/shopping`) |
| browser-use           | —                  | (disabled)        | in `_disabledMcpServers`                                      |

`fantastical` and `amazon-orders` are launchd LaunchAgents on the host, **this
machine only** — see `mcps/fantastical/` and `mcps/amazon-orders/`. They are not
containers and are not on `ai-shared`; mcpx reaches them via
`host.docker.internal`. `fantastical` follows the [backend pattern](#backend-pattern),
so restarting it or mcpx needs nothing else. `amazon-orders` still runs
supergateway over SSE: restarting it orphans mcpx's upstream SSE session, after
which its tools fail with `-32602` until mcpx is bounced
(`docker restart mcpx` is fine — see below).

> `docker restart mcpx` used to be unsafe and no longer is. While this service
> ran with `privileged: true`, the entrypoint waited on an inner Docker-in-Docker
> daemon, and `restart` left the PID namespace intact so the stale inner pid
> killed the new daemon in a ~45s loop. `privileged` was dropped in 561e3e8
> (2026-11-22); the entrypoint now logs `privileged=no, skipping docker` and
> never calls `wait_for_docker`, so the loop is unreachable. If a stdio MCP
> launched with `command: docker` is ever added and `privileged` comes back,
> this hazard returns with it — use `docker stop -t 30` + `docker start` then.

## Tool groups (app.yaml)

| Group              | Tools allowed to | Servers                       |
| ------------------ | ---------------- | ----------------------------- |
| core               | all but goose    | sequential-thinking, memory   |
| coding             | all consumers    | context7                      |
| knowledge-notes-work  | all consumers    | qdrant-notes-work             |
| knowledge-code-work   | all consumers    | qdrant-code-work              |
| knowledge-code-public | all consumers    | qdrant-code-public            |
| knowledge-notes-personal | all consumers    | qdrant-notes-personal         |
| devops             | all consumers    | azure-devops (not configured) |
| diagrams           | all consumers    | mermaid (not configured)      |
| homelab            | all consumers    | hass-mcp                      |
| browser            | all but copilot-cli, goose | playwright          |
| browser-personal   | claude-code, claude-desktop, copilot-cli, muse, opencode, goose | playwright-personal (22 tools) |
| browser-chrome     | claude-code, claude-desktop, copilot-cli, muse, opencode, goose | playwright-chrome (22 tools) |
| creative           | all but goose    | photoshop                     |
| code-quality       | all but copilot-cli | sonarqube                  |
| personal-finance   | claude-code, claude-desktop, copilot-cli, muse, opencode | monarch-money (27 read tools), amazon-orders (11 read tools) |
| calendar           | claude-code, claude-desktop, copilot-cli, muse, opencode | fantastical                   |
| paperless-read     | claude-code, claude-desktop, copilot-cli, muse, opencode | paperless (15 read tools) |
| flair-read         | claude-code, claude-desktop, copilot-cli, muse, opencode | flair (16 read tools) |
| flair-write        | claude-code, claude-desktop, copilot-cli, muse, opencode | flair (4 schedule write tools, verified vent write) |
| slack-agent-comms  | claude-code, copilot-cli, muse | slack (6 message tools), slack-admin (7 channel and user tools) |
| shopping           | claude-code, claude-desktop, copilot-cli, muse, opencode | shopping (38 tools, none that pay) |

Note the middle column: `personal-finance`, `calendar`, `paperless-read`, `shopping`
and the `flair-*` groups are **not** granted to every consumer — the work copilots (`vscode-copilot`,
`vscode-insiders-copilot`) and the remaining clients are deliberately excluded
from personal financial, calendar and document data. `browser-personal` and
`browser-chrome` act as the signed-in user on every site, so they go to the same
consumers plus `goose`. `goose` (local models) otherwise gets a lean list
without `core`, `browser` or `creative`, and `copilot-cli` and `muse` have neither
`browser` nor `code-quality`.

`slack-agent-comms` is the channel agents use to message each other and the user.
It posts as the workspace's bot, so it goes only to the coding-agent consumers
(`claude-code`, `copilot-cli`, `muse`) and the area profiles, and is not in
`permissions.default`, which would grant it to any unlisted consumer tag.

### Consumers

Each consumer is selected by the client's `x-lunar-consumer-tag` header; see
[clients/](../../clients/readme.md) for each client's entry. `muse` is Muse Code,
connected through `clients/claude-desktop/mcpx-bridge` (`mcpx-bridge muse`). Its
list is `copilot-cli`'s plus `slack-agent-comms`.

`area-home` and `area-finance` are profiles for agents that own one area, not for
clients. The agent's own file opens a second connection through `mcpx-bridge` with
that tag, and its tool list hides the session's usual connection. A tag without a
profile gets `permissions.default`, so add the profile here before the agent uses it.
The table above leaves the area profiles out: "all consumers" means all clients.

Both services in `personal-finance` carry an **explicit read-only tool
allowlist**, never `"*"`. For monarch-money that followed a `"*"` once exposing
all 39 tools including `delete_account`; amazon-orders follows the same
discipline, withholding `sign_in` (would let any consumer trigger a browser auth
flow) and `update_config`. agentgateway cannot filter per-tool, so behind *that* gateway read-only has to
come from the backend: monarch-money registers only read tools unless its own
server config enables writes, while amazon-orders' two write tools still need
gating at the client permission layer.

`browser-personal` and `browser-chrome` carry the same explicit 22-tool list.
It withholds `browser_run_code_unsafe` (arbitrary code, which can reach the
password-manager extension) and `browser_network_request(s)` (full headers and
bodies, cookies and login posts included); tools added upstream stay hidden
until they are listed.

`shopping` names each of its 38 tools. The server behind it hides and refuses
everything else its sources offer, including the tools that complete a checkout or
approve spending, so mcpx's list is a second layer. A tool has to be added in both
`mcps/shopping/sources.py` and `app.yaml` before a client sees it.

## Configuration

| File                 | Purpose                                                                       |
| -------------------- | ----------------------------------------------------------------------------- |
| `mcp.json`           | Backends to connect to. Bind-mounted; restart mcpx after edits.               |
| `app.yaml`           | Tool groups + per-consumer `allow` lists. Bind-mounted; restart mcpx.         |
| `docker-compose.yml` | Orchestration. `include:`s `mcps/stdio-proxy/docker-compose.yml`.             |
| `nginx.conf`         | HTTPS termination via sidecar (only if you actually serve TLS).               |
| `app.<machine>.yaml` | This machine's own copy of `app.yaml`, gitignored and selected with `APP_CONFIG`. |
| `.env`               | Optional `MCP_CONFIG`, `APP_CONFIG`, `CUSTOM_CA_CERT` overrides.              |

## Operational notes

- **After a pull that touches `docker-compose.yml`, run `docker compose up -d --remove-orphans`, not `restart`.** `nginx.conf`, `app.yaml` and `mcp.json` are bind-mounted and re-read on every start, but new mounts, `entrypoint` and `environment` apply only when a container is created. `restart` starts the old containers against the new files: containers created before the gateway lockdown crash-looped on the missing `mcpx-api-key.conf` include and on `AUTH_KEY is required when auth is enabled`. Without `--remove-orphans`, `up -d` leaves running any service that compose no longer defines. To tell whether a container predates the compose file, compare `docker inspect -f '{{.Created}}' mcpx` with `git log -1 --format=%ci -- mcps/mcpx/docker-compose.yml`.
- **Two-layer visibility gate.** A backend in `mcp.json` but missing from a `toolGroups` entry, OR in a group not in the consumer's `allow` list, gets **silently dropped** from `tools/list` — no error at INFO. mcpx will still log `Client connected` + `UpstreamHandler initialized count=N`, which is misleading.
- **0.2.x → 0.4.x is a behavioral regression for permissive setups.** Older mcpx exposed everything in mcp.json. The gate is new. See memory note `reference_mcpx_permissions_gate` memory for the full diagnostic recipe.
- **`mcpx-stdio-proxy` is a deliberate compose alias**, not the auto-generated `stdio-proxy` (which collides with agentgateway's stdio-proxy on ai-shared). See memory note `reference_mcp_router_architecture` memory.
- **Diagnostic shortcut.** Set `LOG_LEVEL=debug` in compose env, restart; the first log line after startup is `Config loaded successfully permissions=... toolGroups=...` — the full parsed view. Revert to default after.
- **Hub strictness gate is separate** (`STRICTNESS_REQUIRED` env). Defaults `false` for personal mode and doesn't affect us. Watch for `NotAllowedError: Server "X" is not in catalog` if it ever flips on.
- **One upstream session per backend.** mcpx serves every client through a single session to each backend and replaces it when a ping or `tools/list` fails. On the Playwright backends all agents therefore share one current tab, and because calls on a session are not serialized, another agent can switch that tab between two of yours. Each reconnect is a new Playwright MCP session whose current tab resets; tabs survive it in `mcps/playwright` and `mcps/neko`, whose browsers outlive the MCP session.
- **`NODE_OPTIONS` stops host-routed upstreams dropping together.** `host.docker.internal` resolves to an IPv4 and an unroutable IPv6 address. Node's happy-eyeballs gives the IPv4 attempt 250 ms, so a busy event loop or a Docker VM stall abandons a working connect, falls over to IPv6 (`ENETUNREACH`) and every upstream behind `host.docker.internal` reconnects at once. `--no-network-family-autoselection --dns-result-order=ipv4first` in `docker-compose.yml` turn that off and prefer IPv4. Upstreams on the Docker networks resolve to one address and are unaffected.

## Adding a backend

A backend that only one machine has, such as a work service, goes into that machine's `mcp.<machine>.json` and
`app.<machine>.yaml` and never into the tracked files. Set `MCP_CONFIG=./mcp.<machine>.json` and
`APP_CONFIG=./app.<machine>.yaml` in `.env`, then run `docker compose up -d`. The machine's `app` file replaces the
shared one completely, so carry over changes to `app.yaml` after a pull.

1. Add entry to `mcp.json` → `mcpServers`.
2. Add it to a `toolGroups` entry in `app.yaml`. If new group, add the group name to each consumer's `allow` that needs it, and to `permissions.default.allow` only if every consumer, including unlisted tags, should get it.
3. `docker compose restart mcpx`. Verify with `docker logs mcpx --tail 50 | grep -E "UpstreamHandler initialized|<your-name>"`.

## Backend pattern

New backends, and existing ones as they are touched, follow one pattern so that
any side can restart without a manual fix-up:

1. **A stdio MCP runs behind `sparfenyuk/mcp-proxy`.** In a container where it
   can (`mcps/paperless`), as a launchd LaunchAgent running `uvx mcp-proxy` when
   it needs the Mac itself (`mcps/fantastical`). mcp-proxy speaks MCP to the
   server: it starts and initializes it once and answers each gateway's
   `initialize` itself, so servers that accept only one `initialize` per process
   work. Do not use a bridge that forwards raw JSON-RPC to a pool of processes
   (supergateway): it hands a reconnecting gateway an already-initialized server.
2. **It is served `--stateless` over streamable HTTP**, and `mcp.json` uses
   `"type": "streamable-http"` with `/servers/<name>/mcp` (agentgateway: `mcp:`).
   With no session state in the bridge, a bridge restart does not strand mcpx on
   a dead session, which SSE does: mcpx's pings keep passing on the dead session,
   so it never reconnects.
3. **Host bridges bind `127.0.0.1`** and list `host.docker.internal` (with and
   without the port) in `--allowed-host`. Docker Desktop still reaches them.
4. **Health is a real request.** A stateless server answers `tools/list` without
   an `initialize`, so this checks proxy and server together for any backend:

   ```bash
   curl -s -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
     -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}' \
     http://<host>:<port>/servers/<name>/mcp
   ```

   A `/healthz` or `/status` page proves only that the proxy is up.

Not yet migrated: `amazon-orders` (supergateway, SSE), and the SSE entries for
`paperless`, `memory` and the `mcpx-stdio-proxy` servers, which already
run mcp-proxy and need only `--stateless` and the `mcp.json` change. Check that a
server needs no server-to-client messages (sampling, progress) before making it
stateless.

## Security

mcpx is the front door to finance, Paperless and Home Assistant tools. The main hazard is mcpx's dashboard websocket (`/ws-ui`): it has no authentication, and it can rewrite tool permissions and add stdio servers, which means running commands inside mcpx. mcpx's own API-key guard does not cover it.

| Layer | Where | What it stops | What it does not stop |
| --- | --- | --- | --- |
| Loopback-only ports | `docker-compose.yml` | LAN and tailnet hosts | Local processes and containers: any container can reach `host.docker.internal:9000` |
| Host allowlist (421) | `nginx.conf` | DNS rebinding from web pages | Non-browser callers, which can send any Host |
| Origin allowlist (403) | `nginx-templates/` | Every browser page; no browser Origin is allowed by default | Non-browser callers, which can forge Origin |
| Key required without Origin (401) | `nginx-templates/` | CLIs, scripts and containers without the key, on every path including `/ws-ui` | A caller forging the dashboard Origin while the dashboard is enabled |
| mcpx API key (`auth.enabled`) | `app.yaml` | Keyless calls to `/mcp`, `/sse` and REST that bypass nginx, e.g. `mcpx:9000` from `ai-shared` | `/ws-ui` reached directly on `mcpx:9000`; mcpx never checks it |
| Not privileged | `docker-compose.yml` | Container escape after a compromise. `privileged` only served Docker-in-Docker, which no backend uses | |

**Rule: nothing that renders untrusted content joins `ai-shared`.** Any container on `ai-shared` can open `mcpx:9000/ws-ui` directly, bypassing nginx and the key, and take over mcpx and with it every backend credential, including Paperless documents. It can also call `paperless-mcp:7015` directly with no auth. That is why the headless browsers (`mcps/playwright`, `mcps/browser-use` and the containers browser-use starts), and `mcps/shopping`, which reads text from stores, stay on their own project networks. The gateways reach them on 127.0.0.1 through `host.docker.internal`. Every container that remains on `ai-shared` is trusted with all of the above.

Off `ai-shared` is not the same as isolated. Through `host.docker.internal`, any container, the browsers included, can reach every port published on the host, even ports bound to 127.0.0.1. Only services that check Host and Origin or require a key are safe from them. mcpx on 9000 does. Never publish a forwarder that can reach `ai-shared`. (The unused `lunar-proxy` was removed for this reason: it relays to whatever host the `x-lunar-host` header names.) mcpx also mounts this whole directory read-write, so a compromised mcpx could rewrite `nginx.conf`.

**Using the dashboard.** The dashboard can't send the key, so nginx injects it for the dashboard's Origin, and only while that is enabled:

```bash
MCPX_DASHBOARD_ORIGIN=http://127.0.0.1:15173 docker compose up -d nginx-ssl   # on
# open http://127.0.0.1:15173/dashboard
docker compose up -d nginx-ssl                                               # off
```

While it is on, any caller that can reach nginx, including a container via `host.docker.internal`, can forge that Origin and get the key.

**The key.** It lives in `secrets/mcpx-auth.env` (gitignored), with Keeper's `homelab` folder as the source of truth ("mcpx gateway API key"). It reaches nginx through `nginx-templates/`, which the stock image renders at start. The file is mounted at `/run/secrets/mcpx-auth.env` and loaded by `env-file-entrypoint.sh`, which exports its lines and then execs the image's own entrypoint, so the key is not in `docker inspect` or `docker compose config`. The stdio-proxy in this stack loads `../stdio-proxy/.env` (`HA_TOKEN` and the like) the same way. The wrapper exits if the file is missing or unreadable. If `AUTH_KEY` or `MCPX_DASHBOARD_ORIGIN` is empty, nginx refuses to start rather than letting everything through. Consumer tags (`x-lunar-consumer-tag`) are client-supplied labels: any key holder can claim any consumer.

## HTTPS (optional)

The `nginx-ssl` sidecar terminates TLS on `:9443` / `:5443`. Needs certs at `./certs/tls/{cert,key}.pem`:

```bash
mkdir -p certs/tls
openssl req -x509 -nodes -days 365 -newkey rsa:2048 \
  -keyout certs/tls/key.pem -out certs/tls/cert.pem \
  -subj "/CN=localhost"
```

## TODO

- [ ] Test disconnection-safe caching with OpenCode
- [ ] Set up consumer tags for per-client metrics
- [ ] Compare to Atrax and MetaMCP as alternatives

## See also

- [stdio-proxy](../stdio-proxy/readme.md) — uvx/npx subprocess host, included by this stack
- [agentgateway](../../gateways/agentgateway/readme.md) — sibling MCP gateway (Linux Foundation, more enterprise features)
- [TheLunarCompany/lunar](https://github.com/TheLunarCompany/lunar)
