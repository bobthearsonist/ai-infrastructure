# neko: logged-in personal browser for agents

A Chromium you sign in to by hand through a web viewer. Agents then drive it as
you through Playwright MCP over CDP, which mcpx exposes as `playwright-personal`
(tool group `browser-personal` in `mcps/mcpx/app.yaml`). Google refuses sign-in
in Playwright-launched browsers but not in one a human signed in to. Untrusted
browsing belongs on the clean `mcps/playwright` browser.

## Layout

| Path | Purpose |
|---|---|
| `docker-compose.yml` | `chromium-personal` (linuxserver/chromium), the `mcp-playwright-personal` sidecar in its network namespace, and the `tailscale-neko` viewer node |
| `config/policies.json` | Managed Chrome policy |
| `config/wrapped-chromium` | Launcher: Chromium sandbox on, stale profile locks cleared |
| `config/tailscale-serve.json` | Serves the viewer on the tailnet |
| `config/google-chrome.conf` | Unused: launcher for the neko (WebRTC) image, for hosts with real host networking |
| `secrets/` | Gitignored: viewer user (`chromium.env`), viewer password (`viewer_password`), one-time `TS_AUTHKEY` (`tailscale.env`) |
| `.env` | Gitignored: `NEKO_TAILNET_ORIGIN=https://neko.<tailnet>.ts.net` |
| `data/` | Gitignored: browser profile with live sessions (`chromium-config/`), tailnet node identity (`tailscale/`) |

## Run

```bash
docker compose up -d
```

mcpx reconnects to a recreated sidecar on its own within a few seconds; don't
restart mcpx for it, since that drops every backend for every client. When
bumping the image, diff `config/wrapped-chromium` against the image's
`/usr/bin/wrapped-chromium`.

## Viewer

`https://neko.<tailnet>.ts.net`, with basic auth from `secrets/`.
`http://localhost:8091` is the local fallback. First-time setup:

1. Generate a one-off Tailscale auth key and put `TS_AUTHKEY=...` in
   `secrets/tailscale.env`.
2. Put `NEKO_TAILNET_ORIGIN` in `.env`. Without it the viewer's stream is
   refused (403).
3. `docker compose up -d`, then disable key expiry on the `neko` machine in the
   Tailscale admin console and delete the auth key.

## Agents and tabs

- All agents share one MCP session, so they share one current tab. After a
  reconnect, the first tab becomes current, and it may be one the viewer opened.
  Open your own tab with `browser_tabs` `new`, and `select` it before acting.
- Tabs live in the browser, so they survive sidecar restarts.

## Downloads

Chromium saves every download, and every PDF, to `/downloads` in
`chromium_personal`. That is a 256 MB tmpfs, so it is never on the host
filesystem, and a recreate empties it.

Filenames come from the website. Never put one into a shell command, because
the host shell would run characters such as `$( )` inside it. Address files by
inode number:

1. `docker exec -u abc chromium_personal ls -lai /downloads`
2. Start the download with `browser_navigate` to the file's URL, or with
   `browser_click` on the site's download button. The navigate call reports
   `Download is starting`; the file is still saved.
3. List again and note the new file's inode number `N` (first column), then
   `docker exec -u abc chromium_personal find /downloads -maxdepth 1 -inum N -exec mv {} /downloads/current.pdf ';'`
4. `docker exec -u abc chromium_personal pdftotext -layout /downloads/current.pdf -`
5. `docker exec -u abc chromium_personal rm /downloads/current.pdf`

Limits:

- Each page load allows one download, so reload the page between files.
- Downloads from plain-HTTP pages stall as `*.crdownload`.
- `docker cp` cannot read a tmpfs. Don't copy files out to the host.
- Playwright MCP's own download handling and `--output-dir` do nothing over
  CDP.

## Security model

- **Exposure:** nothing is published beyond `127.0.0.1`. The viewer is
  tailnet-only (Serve, never Funnel), and CDP is reachable only from inside the
  browser's network namespace. The MCP endpoint (`127.0.0.1:7016`) has no
  authentication, so anything that reaches it can act as you on every signed-in
  site.
- **Viewer:** `SELKIES_ALLOWED_ORIGINS` stops other pages from hijacking the
  viewer's websocket. The Chromium sandbox is on, which needs
  `seccomp:unconfined`, and `HARDEN_DESKTOP` removes the desktop's terminal and
  file transfer.
- **Tools withheld from agents:** mcpx withholds `browser_run_code_unsafe` and
  `browser_network_request(s)`. New upstream tools stay hidden until they are
  listed in `app.yaml`.
- **Snapshots:** page snapshots include form field values, passwords among
  them. Don't snapshot a page with a filled credential. Snapshot files stay in
  the sidecar until it is recreated.
- **Keeper:** `DeveloperToolsAvailability` must stay `0`. It keeps CDP out of
  extension pages, so agents cannot drive Keeper, including a vault export into
  `/downloads`. It does not protect Keeper's web vault, which is an ordinary
  site.
- **Downloaded files are untrusted:** any page can drop files with names it
  chooses, popups included, until the 256 MB cap fills. `DownloadRestrictions:
  1` still allows `.exe`, `.dmg` and `.command`; the tmpfs is `noexec`.
- **Never mount `/downloads` into the sidecar:** an upload only works for a
  path that exists in the sidecar, and the browser then reads its own copy of
  that path.
- **Account numbers:** text an agent reads from a statement, account numbers
  included, ends up in its transcript.
- **Guardrails:** agent rules for Keeper, sign-in hand-off and prompt injection
  live in machine-local agent instructions. They are guidance, not a security
  boundary.
