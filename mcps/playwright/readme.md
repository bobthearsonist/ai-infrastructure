# Playwright MCP

Microsoft's official Playwright MCP server for browser automation capabilities using [Playwright](https://playwright.dev/).

- 📖 **Docs**: <https://github.com/microsoft/playwright-mcp>
- 🐳 **Image**: `mcr.microsoft.com/playwright/mcp:latest`

## Features

- Fast and lightweight - uses Playwright's accessibility tree, not pixel-based input
- LLM-friendly - no vision models needed, operates on structured data
- Deterministic tool application - avoids ambiguity of screenshot-based approaches

## Layout

Two containers from the same image:

| Service | Role |
|---------|------|
| `chromium` (`playwright_chromium`) | Long-lived headless Chromium, CDP on `127.0.0.1:9222` inside its network namespace only. Publishes port 7007. |
| `mcp_playwright` | MCP server, `network_mode: service:chromium`, attaches with `--cdp-endpoint`. |

Tabs belong to the browser, not to an MCP session, so they survive gateway
reconnects and MCP server restarts, and concurrent sessions share one browser
instead of failing with "Browser is already in use". `--shared-browser-context`
on a server-launched browser is no substitute: that context closes when the last
session disconnects, so a gateway reconnect still starts from a blank tab.
After a reconnect the server's current tab resets: agents should list tabs and
select their own. The profile lives in the container and resets when the stack
is recreated.

The MCP server keeps Playwright MCP's default client heartbeat: a session ends
when one ping goes unanswered for 5 s. With the browser outliving the session,
that costs mcpx a reconnect, not tabs.

## Updating

Watchtower is deliberately not enabled for this stack. `mcp_playwright` shares
the browser container's network namespace by container ID, so replacing the
browser container alone leaves the MCP server attached to a namespace that no
longer exists. Update both together, which also keeps the browser and the MCP
client on the same Playwright build:

```sh
docker compose pull && docker compose up -d
```

mcpx reconnects to the recreated stack on its own within a few seconds; it does
not need a restart.

## Port

| Port | Protocol | Description |
|------|----------|-------------|
| 7007 | HTTP     | MCP endpoint (`/mcp`) and SSE (`/sse`) |

## Healthcheck

The official Playwright MCP image intentionally has no `/health` endpoint to stay minimal ([rejected PR #1054](https://github.com/microsoft/playwright-mcp/pull/1054)).

We use a **TCP port check** for the healthcheck because:

1. **No side effects** - TCP handshake doesn't trigger MCP protocol or create sessions
2. **No orphaned connections** - Unlike SSE which holds connections open
3. **No log spam** - Doesn't hit application-level logging
4. **Minimal overhead** - Kernel-level check only

The tradeoff is it only confirms "process is listening" not "application logic is working", but for this simple Node.js server, if the HTTP server is listening, the MCP logic is ready.

## Links

- [GitHub Repository](https://github.com/microsoft/playwright-mcp)
- [Standalone MCP Server Docs](https://github.com/microsoft/playwright-mcp?tab=readme-ov-file#standalone-mcp-server)
