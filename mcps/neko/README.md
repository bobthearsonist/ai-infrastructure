# neko: logged-in personal browser for agents

A Chromium you sign in to by hand through a web viewer. Agents then drive it as
you through Playwright MCP over CDP, which mcpx exposes as `playwright-personal`.
A downloads server beside it exposes `downloads-personal`. Both are in tool group
`browser-personal` in `mcps/mcpx/app.yaml`.

Google refuses sign-in in Playwright-launched browsers, but not in one a human
signed in to. Untrusted browsing belongs on the clean `mcps/playwright` browser.

## Layout

| Path | Purpose |
|---|---|
| `docker-compose.yml` | `chromium-personal` (linuxserver/chromium); the `mcp-playwright-personal` sidecar in its network namespace; `mcp-downloads-personal`; the `tailscale-neko` viewer node |
| `config/policies.json` | Managed Chrome policy |
| `config/wrapped-chromium` | Launcher: Chromium sandbox on, stale profile locks cleared, relaunch backoff |
| `config/tailscale-serve.json` | Serves the viewer on the tailnet |
| `config/google-chrome.conf` | Unused: launcher for the neko (WebRTC) image, for hosts with real host networking |
| `downloads-mcp/` | The downloads MCP server |
| `secrets/` | Gitignored. Viewer user (`chromium.env`), viewer password (`viewer_password`) and a one-time `TS_AUTHKEY` (`tailscale.env`) |
| `.env` | Gitignored. `NEKO_TAILNET_ORIGIN=https://neko.<tailnet>.ts.net` |
| `data/` | Gitignored. Browser profile with live sessions (`chromium-config/`) and the tailnet node identity (`tailscale/`) |

## Run

```bash
docker compose up -d --build
```

`--build` rebuilds the downloads server after changes to `downloads-mcp/`.

- **mcpx reconnects on its own.** It picks up a recreated sidecar within a few
  seconds. Don't restart mcpx for it: that drops every backend for every client.
- **Recreate anything that joins the browser's network namespace.** A container
  with `network_mode: container:chromium_personal` cannot rejoin after
  `chromium_personal` is recreated, so recreate it too.
- **Chromium reopens on its own.** `RESTART_APP` turns on the image's watchdog,
  which relaunches Chromium about a second after its last window closes or it
  crashes. If it exits within 10 seconds of starting, `config/wrapped-chromium`
  waits 15 seconds first. To keep the browser closed, stop the container.
- **Bumping the image:** diff `config/wrapped-chromium` against the image's
  `/usr/bin/wrapped-chromium`.

## Viewer

`https://neko.<tailnet>.ts.net`, with basic auth from `secrets/`.
`http://localhost:8091` is the local fallback.

First-time setup:

1. Generate a one-off Tailscale auth key and put `TS_AUTHKEY=...` in
   `secrets/tailscale.env`.
2. Put `NEKO_TAILNET_ORIGIN` in `.env`. Without it, the viewer's stream is
   refused with a 403.
3. Run `docker compose up -d`. Then disable key expiry on the `neko` machine in
   the Tailscale admin console, and delete the auth key.

## Agents and tabs

- **Agents share one current tab.** They all use one MCP session. After a
  reconnect, the first tab becomes current, which may be one the viewer opened.
  Open your own tab with `browser_tabs` `new`, and `select` it before acting.
- **Tabs survive sidecar restarts,** because they live in the browser.

## Downloads

Chromium saves every download to the `downloads` volume, and PDFs download
instead of opening in the viewer. Use the `downloads-personal` tools:

| Tool | What it does |
|---|---|
| `downloads_list` | Files, newest first. Files still downloading are counted, not listed. |
| `downloads_read` | A file as text: PDF, Office, HTML and ZIP contents as markdown, and CSV and other text files as they are. Images come back as images. Long text comes in pages via `offset` and `length`. `include_file` also returns the file itself, up to 5 MB. |
| `downloads_delete` | Deletes a file. Delete files when done; nothing expires on its own. |

- `browser_navigate` to a download URL reports `Download is starting`; the file
  is still saved. Playwright MCP's own download handling does not work over CDP.
- Downloads from plain-HTTP pages stall and never finish.
- The volume lives on the Docker VM's disk until a file is deleted.

## Security model

- **Exposure:** nothing is published beyond `127.0.0.1`.
  - The viewer is tailnet-only, through Tailscale Serve, never Funnel.
  - CDP (9222) is reachable only from inside the browser's network namespace.
  - The MCP endpoints (7016 for the browser, 7021 for downloads) have no
    authentication. Anything that reaches 7016 can act as you on every
    signed-in site.
- **Viewer:** `SELKIES_ALLOWED_ORIGINS` stops other pages from hijacking the
  viewer's websocket. The Chromium sandbox is on, which needs
  `seccomp:unconfined`. `HARDEN_DESKTOP` removes the desktop's terminal and file
  transfer.
- **Withheld tools:** mcpx withholds `browser_run_code_unsafe` and
  `browser_network_request(s)`. New upstream tools stay hidden until they are
  listed in `app.yaml`.
- **Snapshots:** page snapshots include form field values, passwords among
  them. Don't snapshot a page with a filled credential. Snapshot files stay in
  the sidecar until it is recreated.
- **Keeper:** `DeveloperToolsAvailability: 0` keeps CDP out of extension
  targets, including Keeper's service worker and pages. It does not cover
  Keeper's content scripts in ordinary pages, which any page-level CDP client
  can reach. Only an unreachable 7016 closes that.
- **Downloads and the sidecar:** never mount the downloads volume into the
  Playwright sidecar. File upload works for any path that exists in the
  sidecar, and the browser then reads its own copy of that path.
- **Guardrails:** agent rules for Keeper, sign-in hand-off and prompt injection
  live in machine-local agent instructions. They are guidance, not a security
  boundary.
