# Client Configuration

How each AI client connects to the MCP servers behind [mcpx](../mcps/mcpx/readme.md), the gateway.

Instructions, skills, agents, plugins and permission rules come from the `ai` repository. Its [Client setup](https://github.com/bobthearsonist/ai/blob/main/docs/client-support.md) comes first.

```mermaid
%%{init: {"theme": "neutral"}}%%
graph TB
  http["Claude Code, Copilot CLI,<br/>VS Code, OpenCode, Goose"]:::outside
  desktop["Claude Desktop,<br/>Muse Code"]:::outside
  area["Area agents:<br/>agents for one area, such<br/>as the home"]:::outside
  bridge["mcpx-bridge<br/>reads the key from its file"]:::ours
  gateway["The gateway, port 9000<br/>checks the key"]:::ours
  tools["The tools that app.yaml<br/>allows for the tag"]:::ours
  http -->|"HTTP, with the key<br/>and the client's tag"| gateway
  desktop -->|"start it with<br/>the client's tag"| bridge
  area -->|"start it with<br/>an area tag"| bridge
  bridge -->|"HTTP, with the key<br/>and that tag"| gateway
  gateway -->|"shows only"| tools
  classDef ours fill:#dcebfb,stroke:#1f5fa8,stroke-width:2px,color:#0d2743
  classDef outside fill:#f3f5f7,stroke:#8a949e,color:#22272c
```

*D1. The two ways to the gateway. Blue is this repository, grey is outside it.*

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

### Through the gateway

This is how every client connects. The gateway in use is [mcpx](../mcps/mcpx/readme.md); [agentgateway](../gateways/agentgateway/readme.md) also exists, but no client uses it.

**Endpoint:** `http://127.0.0.1:9000/mcp` (or `https://localhost:9443/mcp` for TLS). Every request needs a consumer tag and the API key, as in the native entries below. Prefer those.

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
extensions:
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
mkdir -p ~/.local/bin
ln -s ~/Repositories/ai-infrastructure/clients/claude-desktop/mcpx-bridge ~/.local/bin/mcpx-bridge
```

Claude Desktop's entry:

```json
"mcpx": {
  "command": "/Users/<you>/.local/bin/mcpx-bridge",
  "args": ["claude-desktop"]
}
```

Muse Code uses the same bridge with its own consumer tag, `"args": ["muse"]`, which selects the `muse` consumer in `mcps/mcpx/app.yaml`.

The bridge reads `AUTH_KEY` from `mcps/mcpx/secrets/mcpx-auth.env`, writes it to `~/.config/mcpx/mcpx-auth.headers` (mode 0600) and passes that file with `--header-file`. The bridge takes Node 20.11.1 from nvm (`nvm install 20.11.1`). On a Mac it stops at once without nvm or without that version. Elsewhere, a computer without nvm uses its own Node. Never pass the key with `--header`: process arguments are readable by every local user through `ps`, and `mcp-remote` does not expand `${VAR}` in `--header` values.

`mcp-remote` gives up after two reconnect attempts, so after an mcpx restart Claude Desktop has no mcpx tools until it is quit and reopened.

#### Area agents (stdio bridge)

An area agent owns one area, such as the home or the finances, and sees only the tools of that area. It doesn't use the entry of the client it runs in. Its agent file opens a connection of its own through `mcpx-bridge`, with an `area-<name>` tag, and its tool list hides the client's usual connection.

On a machine that runs area agents:

1. Create the `~/.local/bin/mcpx-bridge` link [above](#claude-desktop-stdio-bridge), even without Claude Desktop. Without it, a session that runs as an area agent has no gateway tools at all.
2. Check that `mcps/mcpx/app.yaml` has a profile for each tag. A tag without one gets the default tools instead of the area's.

[mcpx, Consumers](../mcps/mcpx/readme.md#consumers) explains the profiles.

#### Rotating the mcpx key

The key has copies in `mcps/mcpx/secrets/mcpx-auth.env` (read by mcpx, nginx and the bridge), `~/.claude.json`, `~/.copilot/mcp-config.json`, `~/.config/opencode/opencode.json`, VS Code's and VS Code Insiders' `User/mcp.json`, Goose's keychain entry and the password manager, if you keep it there. A machine may run its own key; the stack is loopback-only, so the key only has to match that machine's clients. After changing the env file, recreate the containers:

```bash
docker compose -f mcps/mcpx/docker-compose.yml up -d --force-recreate --no-deps mcpx nginx-ssl
```

Then reconnect every client (`/mcp` in Claude Code, a full quit and reopen of Claude Desktop).

### Directly to one server

To test one server without the gateway, connect to its own address from [Ports](../docs/ports.md), such as
`http://127.0.0.1:7020/servers/qdrant-notes-work/sse`. OpenCode takes it as `"type": "remote"`. Don't leave such an entry in
place: it passes by the key and the tool lists.

## LLM Proxy (Context Lens)

[Context Lens](../platform/context-lens/README.md) intercepts LLM API traffic for context window analysis. Clients that call the Anthropic API directly (Claude Code) are routed through the proxy via `ANTHROPIC_BASE_URL`. Clients using gateway providers (OpenCode via `github-copilot/`) are unaffected.

See the [Context Lens README](../platform/context-lens/README.md#client-configuration) for setup and troubleshooting.
