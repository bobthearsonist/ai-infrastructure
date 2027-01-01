# Client Configuration

Configuration for connecting AI clients to the MCP infrastructure.

## Shared Workspace Hooks

The Graphify reminder hooks moved to the public `ai` repo as the
[graphify-reminders plugin](https://github.com/bobthearsonist/ai/blob/main/plugins/graphify-reminders/README.md).

## MCP Config File Locations

Each client documents where it reads MCP servers and in what format, and those details change between releases, so read the client's own page. The mcpx entry for each client is under [Connection Patterns](#connection-patterns).

| Client | MCP documentation |
|--------|-------------------|
| Claude Code | [Connect Claude Code to tools via MCP](https://code.claude.com/docs/en/mcp) |
| Claude Desktop | [Connect to local MCP servers](https://modelcontextprotocol.io/docs/develop/connect-local-servers) |
| Copilot CLI, VS Code | [Adding MCP servers for Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-mcp-servers), [VS Code MCP configuration reference](https://code.visualstudio.com/docs/agents/reference/mcp-configuration) |
| OpenCode | [MCP servers](https://opencode.ai/docs/mcp-servers) |
| Cline | [MCP](https://docs.cline.bot/mcp/mcp-overview) |
| Kilo Code | [Using MCP in Kilo Code](https://kilo.ai/docs/automate/mcp/using-in-kilo-code) |
| Goose | [Using Extensions](https://goose-docs.ai/docs/getting-started/using-extensions/) |

## Connection Patterns

There are two ways clients connect to MCP servers:

### 1. Via gateway (centralized)

All MCPs behind a single endpoint with auth, RBAC, and metrics. The gateway in use is [mcpx](../mcps/mcpx/readme.md); [agentgateway](../gateways/agentgateway/readme.md) also exists, but no client uses it.

**Endpoint:** `http://127.0.0.1:9000/mcp` (or `https://localhost:9443/mcp` for TLS). Every request needs a consumer tag and the API key, as in the native entries below. Prefer those.

For agentgateway (`http://localhost:3847/mcp`), clients can bridge stdio to HTTP with `mcp-remote`:

```json
{
  "command": "npx",
  "args": ["--prefer-online", "-y", "mcp-remote", "http://localhost:3847/mcp", "--header", "x-client-id: your-client-name"]
}
```

> **Note:** Claude Desktop on Windows requires `npx.cmd` instead of `npx`.

#### Claude Code (native HTTP)

Claude Code speaks streamable HTTP natively, so it connects to [mcpx](../mcps/mcpx/readme.md) without the `mcp-remote` bridge. User-scope entry in `~/.claude.json`:

```json
"mcpx": {
  "type": "http",
  "url": "http://127.0.0.1:9000/mcp",
  "headers": {
    "x-lunar-consumer-tag": "claude-code",
    "x-lunar-api-key": "<AUTH_KEY from mcps/mcpx/secrets/mcpx-auth.env>"
  }
}
```

Edit the JSON, or have a script copy the key in from the env file. Don't pass the real key to `claude mcp add -H`: it would sit in the process list while the command runs and in your shell history afterwards.

Use `127.0.0.1`, not `localhost`: on Windows with WSL, `localhost` resolves to `::1` first, where `wslrelay` holds the port and resets the connection.

#### Copilot, OpenCode and VS Code (native HTTP)

The same two headers, in each client's own shape. The tag must be a consumer in `mcps/mcpx/app.yaml`, which decides the tools the client sees.

| Client | File | Entry | Tag |
| --- | --- | --- | --- |
| Copilot CLI and VS Code's Copilot harness | `~/.copilot/mcp-config.json` (`$COPILOT_HOME` if set) | `mcpServers.mcpx`: `"type": "http"`, `url`, `headers` | `copilot-cli` |
| OpenCode | `~/.config/opencode/opencode.json` | `mcp.mcpx`: `"type": "remote"`, `url`, `headers` | `opencode` |
| VS Code Local harness (deprecated) | `Code/User/mcp.json`, `Code - Insiders/User/mcp.json` (`%APPDATA%`, `~/Library/Application Support`) | `servers.mcpx`: `"type": "http"`, `url`, `headers` | `vscode-copilot`, `vscode-insiders-copilot` |

VS Code's Copilot harness reads the Copilot CLI file directly, so one entry serves both and both get the `copilot-cli` tools. The profile `mcp.json` is the editor-managed format of the Local harness, which VS Code deprecates and removes in February 2027; the Copilot harness reads it only through editor forwarding. See [VS Code's MCP configuration reference](https://code.visualstudio.com/docs/agents/reference/mcp-configuration).

Prefer these native entries to an `npx mcp-remote` bridge, which would carry the key on its command line (see Claude Desktop below).

#### Troubleshooting a client

| Symptom | Look at |
| --- | --- |
| Every mcpx tool missing, `ECONNRESET` | `docker ps` for `mcpx` and `mcpx-ssl-proxy`, then whether the URL says `localhost` |
| 401, or `Dynamic Client Registration rejected ... Cannot POST /register` | the `x-lunar-api-key` header is missing or wrong |
| One client sees fewer tools than another | that consumer's `allow` list in `mcps/mcpx/app.yaml` |
| `mcpx-ssl-proxy` restarting, or mcpx logging `AUTH_KEY is required when auth is enabled` | containers older than `docker-compose.yml`, or `secrets/mcpx-auth.env` missing: see [Operational notes](../mcps/mcpx/readme.md#operational-notes) |

Remote HTTPS MCP servers (e.g. a local Work instance's `https://<host>/<instance>/mcp/` endpoint, authenticated with an `x-api-key` header) use the same `type: http` shape. Claude Code validates TLS against the Windows certificate store as well as its bundled CAs (`CLAUDE_CODE_CERT_STORE` defaults to `bundled,system`), so a self-signed IIS certificate that Windows trusts needs no `NODE_TLS_REJECT_UNAUTHORIZED=0`.

#### Goose (native HTTP)

Goose's `streamable_http` extension type sends custom headers and expands `${VAR}` in header values from `env_keys`, resolved from the environment first and then Goose's keychain secret store. Entry in `~/.config/goose/config.yaml`:

```yaml
mcpx:
  enabled: true
  type: streamable_http
  name: mcpx
  uri: http://127.0.0.1:9000/mcp
  headers:
    x-lunar-consumer-tag: goose
    x-lunar-api-key: ${MCPX_API_KEY}
  envs: {}
  env_keys:
  - MCPX_API_KEY
  timeout: 600
```

Store the key once in Goose Desktop (Extensions > mcpx > Edit, environment variable `MCPX_API_KEY`) or through `goose configure`. Goose 1.61 has no non-interactive `set-secret` command. Apps launched from the Dock do not see shell environment variables, so the keychain entry is what Goose Desktop uses.

Quit Goose Desktop before editing `config.yaml` by hand: it writes its in-memory extension list back on save and overwrites hand edits.

#### Claude Desktop (stdio bridge)

`claude_desktop_config.json` only starts local commands; it skips any entry with a URL and no command, and remote Connectors run from Anthropic's servers, which cannot reach `127.0.0.1`. Claude Desktop therefore reaches mcpx through [`claude-desktop/mcpx-bridge`](claude-desktop/mcpx-bridge), which runs a pinned `mcp-remote` with the key in a header file:

```bash
ln -s ~/Repositories/ai-infrastructure/clients/claude-desktop/mcpx-bridge ~/.local/bin/mcpx-bridge
```

```json
"mcpx": {
  "command": "/Users/<you>/.local/bin/mcpx-bridge",
  "args": ["claude-desktop"]
}
```

Muse Code uses the same bridge with its own consumer tag, `"args": ["muse"]`, which selects the `muse` consumer in `mcps/mcpx/app.yaml`. Agents that own one area use it too, with an `area-<name>` tag. Without the link above, a session that runs as such an agent has no gateway tools at all.

The bridge reads `AUTH_KEY` from `mcps/mcpx/secrets/mcpx-auth.env`, writes it to `~/.config/mcpx/mcpx-auth.headers` (mode 0600) and passes that file with `--header-file`. Never pass the key with `--header`: process arguments are readable by every local user through `ps`, and `mcp-remote` does not expand `${VAR}` in `--header` values.

`mcp-remote` gives up after two reconnect attempts, so after an mcpx restart Claude Desktop has no mcpx tools until it is quit and reopened.

#### Rotating the mcpx key

The key has copies in `mcps/mcpx/secrets/mcpx-auth.env` (read by mcpx, nginx and the bridge), `~/.claude.json`, `~/.copilot/mcp-config.json`, `~/.config/opencode/opencode.json`, VS Code's and VS Code Insiders' `User/mcp.json`, Goose's keychain entry and Keeper. A machine may run its own key instead of Keeper's; the stack is loopback-only, so the key only has to match that machine's clients. After changing the env file, recreate the containers:

```bash
docker compose -f mcps/mcpx/docker-compose.yml up -d --force-recreate --no-deps mcpx nginx-ssl
```

Then reconnect every client (`/mcp` in Claude Code, a full quit and reopen of Claude Desktop).

### 2. Direct SSE (per-MCP)

Clients connect directly to individual MCP SSE endpoints. Used for MCPs that expose their own SSE server (e.g., qdrant-mcp on `:7020`).

```json
{
  "command": "npx",
  "args": ["--prefer-online", "-y", "mcp-remote", "http://localhost:7020/servers/qdrant-work/sse"]
}
```

OpenCode supports SSE natively without `mcp-remote`:

```json
{
  "type": "remote",
  "url": "http://localhost:7020/servers/qdrant-work/sse",
  "enabled": true
}
```

### Client Identification

When using agentgateway, include an `x-client-id` header for tracking:

| Client | Header Value |
|--------|-------------|
| VS Code Copilot | `x-client-id: vscode-copilot` |
| Claude Desktop | `x-client-id: claude-desktop` |
| OpenCode | `x-client-id: opencode` |
| Cline | `x-client-id: cline` |
| Kilo Code | `x-client-id: kilocode` |
| Goose | `x-client-id: goose` |

## LLM Proxy (Context Lens)

[Context Lens](../platform/context-lens/README.md) intercepts LLM API traffic for context window analysis. Clients that call the Anthropic API directly (Claude Code) are routed through the proxy via `ANTHROPIC_BASE_URL`. Clients using gateway providers (OpenCode via `github-copilot/`) are unaffected.

See the [Context Lens README](../platform/context-lens/README.md#client-configuration) for setup and troubleshooting.

## Symlinks

Symlink client config files into this directory for version control. Use `ln -s` (macOS/Linux) or `mklink` (Windows, elevated).

| Source (actual config) | Target (this repo) |
|------------------------|--------------------|
| `{APPDATA}/Code/User/mcp.json` | `copilot/vscode-user.json` |
| `{APPDATA}/Claude/claude_desktop_config.json` | `claude/claude_desktop_config.json` |
| `{APPDATA}/Code/User/globalStorage/saoudrizwan.claude-dev/settings/cline_mcp_settings.json` | `cline/mcp_settings.json` |
| `{APPDATA}/Code/User/globalStorage/kilocode.kilo-code/settings/mcp_settings.json` | `kilocode/mcp_settings.json` |
| `~/.config/goose/config.yaml` | `goose/config.yaml` |

`{APPDATA}` = `%APPDATA%` on Windows, `~/Library/Application Support` on macOS.

## User Instructions, Agents, and Skills

Instructions, agents and skills are shared across clients from the [ai repository](https://github.com/bobthearsonist/ai). Its [client support guide](https://github.com/bobthearsonist/ai/blob/main/docs/client-support.md) covers which client loads what from it, and the settings that wire each client up.
