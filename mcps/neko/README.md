# neko: logged-in personal browser for agents

A Chromium you sign in to by hand (Google, Amazon, ...) through a web viewer,
which agents then drive as you through Playwright MCP over CDP. mcpx exposes it
as `playwright-personal` (tool group `browser-personal`; `mcps/mcpx/app.yaml`
lists the consumers granted it). Untrusted browsing belongs on the clean
`mcps/playwright` browser instead.

Google refuses sign-in in Playwright-launched browsers; a normally launched
browser that a human signs in to, attached to later over CDP, is not flagged.

## Layout

| Path | Purpose |
|---|---|
| `docker-compose.yml` | `chromium-personal` (linuxserver/chromium, Selkies viewer) and the `mcp-playwright-personal` sidecar sharing its network namespace |
| `config/policies.json` | Managed Chrome policy: Keeper force-installed, other extensions and downloads blocked |
| `config/wrapped-chromium` | Replaces the image's launcher: Chromium sandbox on, stale profile locks cleared |
| `config/tailscale-serve.json` | Serve config for the `tailscale-neko` sidecar: `https://neko.<tailnet>.ts.net` → the viewer |
| `config/google-chrome.conf` | Unused here: the neko (WebRTC) image's launcher, kept for hosts with real host networking |
| `secrets/chromium.env` | Gitignored. `CUSTOM_USER` for the viewer's basic auth |
| `secrets/viewer_password` | Gitignored, mode 600. The viewer's basic-auth password, mounted as a file (`FILE__PASSWORD`) so it stays out of `docker inspect` |
| `secrets/tailscale.env` | Gitignored. `TS_AUTHKEY`, a one-time key used only when the `neko` node first joins |
| `.env` | Gitignored. `NEKO_TAILNET_ORIGIN=https://neko.<tailnet>.ts.net` |
| `data/chromium-config/` | Gitignored. Browser home and profile (`profile/`); holds live sessions |
| `data/tailscale/` | Gitignored. The `neko` node's identity; delete it and the node must rejoin |

## Run

```bash
docker compose up -d
```

mcpx reconnects to a recreated sidecar by itself: its upstream watchdog's next
ping on the old session fails, and it connects to `playwright-personal` again a
few seconds later (`docker logs mcpx` shows `Upstream server ping failed,
triggering reconnect`, then `Client connected`). Do not restart mcpx for this.
A restart drops every backend for every client, and Claude Desktop's mcp-remote
bridge stops retrying after one, so Desktop would need relaunching too. Only if
the tools still fail a minute later and those log lines are missing, restart it
with `docker stop -t 30 mcpx && docker start mcpx`.

When bumping the image, diff `config/wrapped-chromium` against the image's
`/usr/bin/wrapped-chromium` and carry over upstream changes.

## Viewer access

The canonical address, from the Mac and every other tailnet device, is
`https://neko.<tailnet>.ts.net` (basic auth from `secrets/chromium.env`). It is
the `tailscale-neko` sidecar's own tailnet node, so it does not change with the
host machine, and a password manager can save the basic-auth login against that
one URL. `http://localhost:8091` remains as a local break-glass path.

First-time setup:

1. Tailscale admin console → Settings → Keys → generate an auth key
   (one-off, not ephemeral).
2. `echo 'TS_AUTHKEY=tskey-auth-...' > secrets/tailscale.env`
3. `echo 'NEKO_TAILNET_ORIGIN=https://neko.<tailnet>.ts.net' > .env`
4. `docker compose up -d`
5. In the admin console, open the `neko` machine and disable key expiry so the
   node does not drop off the tailnet after 180 days. The auth key can then be
   deleted from `secrets/tailscale.env`; the node identity lives in
   `data/tailscale/`.

Without `NEKO_TAILNET_ORIGIN` the viewer page loads but its stream websocket is
refused (403). Tailnet ACLs decide who reaches the node; give it no more access
than the devices that should drive this browser.

## Agents and tabs

- Tabs live in `chromium_personal`, so they survive mcpx reconnects and sidecar
  restarts. The sidecar keeps Playwright MCP's default 5 s client heartbeat; a
  missed ping costs mcpx a reconnect, not tabs.
- mcpx serves every agent through one MCP session, so agents share one current
  tab and any agent's call can switch it.
- Each new session (first attach or mcpx reconnect) makes the first existing tab
  current, which can be one opened in the viewer. Until an agent opens or
  selects its own tab, `browser_navigate` drives that tab. `browser_tabs`
  `list` shows every open tab's title and URL, viewer tabs included.
- A tab opened with `browser_tabs` `new` can stay behind the one the viewer
  shows; `browser_tabs` `select` brings it to the front.

## Security model

- Nothing is published beyond `127.0.0.1`; the tailnet viewer goes through
  the `tailscale-neko` sidecar's Serve config (tailnet only, never Funnel). CDP (9222) is never published: only containers inside the
  browser's network namespace reach it (the sidecar, and any stack that joins
  it with `network_mode: container:chromium_personal`). Recreate those after
  recreating `chromium_personal`; a plain restart cannot rejoin a namespace
  whose container ID changed.
- `SELKIES_ALLOWED_ORIGINS` blocks cross-site WebSocket hijacking of the viewer.
  The image's default (`*`) would let any page in a browser holding the
  viewer's basic auth drive this browser.
- The Chromium sandbox is on, which requires `seccomp:unconfined` on Docker
  Desktop. `HARDEN_DESKTOP` removes the viewer desktop's terminal, sudo and file
  transfer.
- `127.0.0.1:7016` (the MCP endpoint) has no authentication, and every
  container on the host can reach it through `host.docker.internal`. Anything
  that reaches it can act as you on every signed-in site.
- mcpx exposes `playwright-personal` through an explicit tool list in
  `mcps/mcpx/app.yaml` (group `browser-personal`) that withholds
  `browser_run_code_unsafe` (arbitrary code, can reach the Keeper extension)
  and `browser_network_request(s)` (full headers and bodies). New upstream
  tools stay hidden until listed there.
- Page snapshots include form field values, passwords included, so an agent
  must not snapshot a page where a credential has been filled in. Action tools
  such as `browser_navigate` and `browser_tabs` `new` also save the snapshot to
  `/home/node/.playwright-mcp/page-*.yml` in `mcp_playwright_personal` and
  return only a link; those files stay there in plain text until the container
  is recreated.
- `DeveloperToolsAvailability: 0` in `config/policies.json` stops DevTools and
  CDP from attaching to policy-installed extensions' own targets, so no CDP
  client can run code in Keeper's service worker or extension pages. Web pages
  stay fully drivable. Value `1` would allow it, and nothing here needs it.
  It does not cover Keeper's content scripts: inside every ordinary page, a
  client with page-level CDP (anything that reaches 9222 or 7016) can see
  Keeper's isolated world and could run code there, which talks to Keeper's
  service worker as Keeper. Only an authenticated or unreachable 7016 closes
  that.
- Keeper stays usable in this browser by design. Agent behaviour around it,
  sign-in hand-off and page-content prompt injection is governed by prompt
  guardrails: machine-local agent instructions kept outside this repo, and a
  condensed copy in Claude Desktop's personal preferences. They are guidance,
  not a security boundary.
