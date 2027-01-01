# AI Infrastructure

**One address on your machine for every tool your AI clients use.** A gateway, mcpx, puts MCP
(Model Context Protocol) servers for notes, code
search, memory, browsers, calendar and home automation behind one port with one key, and shows each client only the
tools it should have. The services run in Docker on your own computer. What the clients themselves load, such as skills
and instructions, comes from the [`ai`](https://github.com/bobthearsonist/ai) repository.

```mermaid
%%{init: {"theme": "neutral"}}%%
graph TB
  clients["AI clients<br/>Claude Code, Copilot, VS Code,<br/>OpenCode, Goose, Claude Desktop"]:::outside
  repo["ai-infrastructure<br/>one gateway, many MCP servers"]:::ours
  own["Your own data<br/>notes, code, documents,<br/>calendar, home"]:::outside
  web["The web<br/>pages, stores, library docs"]:::outside
  clients -->|"tool calls, with a key<br/>and the client's name"| repo
  repo -->|"searches, reads, changes"| own
  repo -->|"browses, looks up"| web
  classDef ours fill:#dcebfb,stroke:#1f5fa8,stroke-width:2px,color:#0d2743
  classDef outside fill:#f3f5f7,stroke:#8a949e,color:#22272c
```

*D1. Who uses it, and what it reaches. Blue is this repository, grey is outside it.*

## Core requirements

1. Every client reaches every MCP server through one address.
2. A client sees only the tools that its entry in `app.yaml` allows.
3. A tool call without the key is refused.
4. The gateway listens on this computer only, never on the network.
5. Notes and code can be searched by meaning, and the index follows changes by itself.

## What runs

*Running* services belong to the usual setup. *Available* ones start only when you start them. `docker compose ls` shows
what runs on a machine.

### Gateways

| Gateway | Description | Status |
| ------- | ----------- | ------ |
| [mcpx](mcps/mcpx/) | Lunar.dev MCP gateway — tool grouping, per-consumer auth/RBAC, control plane UI | ✅ Running |
| [agentgateway](gateways/agentgateway/readme.md) | Linux Foundation MCP gateway — stateless SSE, CORS, OTLP traces. No client uses it | ⬚ Available |

### MCP Servers

*Standalone* servers have a container of their own. *stdio* servers run inside the gateway's stack. A *host bridge* runs on
the Mac itself, without Docker: [why](docs/architecture.md#bridges-on-the-host).

| MCP | Type | Description | Status |
| --- | ---- | ----------- | ------ |
| [context7](mcps/context7/readme.md) | Standalone | Library documentation lookup | ✅ Running |
| [qdrant-mcp](mcps/qdrant-mcp/README.md) | Standalone | Search by meaning over your notes and code. Watchers keep the index current | ✅ Running |
| [memory](mcps/memory/readme.md) | Standalone | Knowledge graph that all agents share | ✅ Running |
| [sequential-thinking](mcps/sequential-thinking/readme.md) | stdio | Chain of thought reasoning | ✅ Running |
| [kapture](mcps/kapture/readme.md) | stdio | Chrome extension bridge | ⬚ Available |
| [stdio-proxy](mcps/stdio-proxy/readme.md) | Template | stdio→SSE bridge (included by gateway stacks) | ✅ Running |
| [playwright](mcps/playwright/readme.md) | Standalone | Browser automation | ✅ Running |
| [browser-use](mcps/browser-use/readme.md) | Standalone | AI browser automation. Turned off in mcpx | ✅ Running |
| [hass-mcp](mcps/hass-mcp/readme.md) | stdio | Home Assistant. Can run as its own container too | ✅ Running |
| [amazon-orders](mcps/amazon-orders/readme.md) | Host bridge | Amazon orders, tracking, invoices, and which order a card charge belongs to | ✅ Running |
| [fantastical](mcps/fantastical/readme.md) | Host bridge | Calendar | ✅ Running |
| [flair-mcp](mcps/flair-mcp/readme.md) | Standalone | Flair smart vents and schedules | ✅ Running |
| [neko](mcps/neko/README.md) | Standalone | Signed-in browser (`playwright-personal`) and its downloads (`downloads-personal`) | ✅ Running |
| [paperless](mcps/paperless/readme.md) | Standalone | Document archive, read-only through mcpx | ✅ Running |
| [playwright-chrome](mcps/playwright-chrome/README.md) | Host bridge | Your everyday Chrome | ✅ Running |
| [shopping](mcps/shopping/readme.md) | Standalone | Finds and prices products from several stores. It can't pay | ✅ Running |
| monarch-money | Standalone | Personal finance, read-only through mcpx. Its compose file is in a private repository | ✅ Running |
| [slack-mcp](mcps/slack-mcp/readme.md) | Standalone | Agents' Slack workspace | ✅ Running |
| [adb-mcp](mcps/adb-mcp/readme.md) | Standalone | Adobe Photoshop | ✅ Running |
| [sonarqube](mcps/sonarqube/) | Standalone | SonarCloud issues and quality gates | ⬚ Available |

### Platform Services

| Service | Description | Status |
| ------- | ----------- | ------ |
| [Context Lens](platform/context-lens/README.md) | LLM API interception proxy + context window analysis UI | ✅ Running |
| [Watchtower](platform/watchtower/) | Label-based auto image updates (24h poll) | ✅ Running |
| [Observability](platform/observability/readme.md) | Prometheus, Grafana, Jaeger, OTel Collector | ✅ Running |
| [Reverse proxy](platform/reverse-proxy/readme.md) | nginx hostname routing for `*.localhost` | ✅ Running |
| [Langfuse](platform/langfuse/README.md) | LLM observability, prompts, evals (includes postgres, redis, clickhouse, minio) | ⬚ Available |

## Quick start

Needs Docker. Run each block from the root of this repository.

1. Create the network that the stacks share:

   ```bash
   docker network create ai-shared
   ```

2. Prepare the gateway. `AUTH_KEY` is the key that every client sends. To share one between machines, put that one in the
   file instead.

   ```bash
   cd mcps/mcpx
   cp .env.example .env
   echo 'MCP_CONFIG=./mcp.json' >> .env
   mkdir -p secrets
   (umask 077; echo "AUTH_KEY=$(openssl rand -hex 32)" > secrets/mcpx-auth.env)
   touch ../stdio-proxy/.env     # secrets of the stdio servers, such as HA_TOKEN
   mkdir -p certs/tls            # nginx doesn't start without a certificate
   openssl req -x509 -nodes -days 365 -newkey rsa:2048 -subj "/CN=localhost" \
     -keyout certs/tls/key.pem -out certs/tls/cert.pem
   ```

3. Start it. The check prints `401`: the gateway is up and asks for the key.

   ```bash
   docker compose -f mcps/mcpx/docker-compose.yml up -d
   curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:9000/mcp
   ```

4. [Connect a client](clients/readme.md), and list its tools.
5. Start the servers you want. Each page in the tables above has the commands. Semantic search needs the most setup:
   [qdrant-mcp](mcps/qdrant-mcp/README.md#setup). If the tools of a server are still missing after it is up, run
   `docker restart mcpx`.

On Windows, read [Windows setup](docs/windows-setup.md) first.

## Deploy a merged change

**A merge changes nothing that runs.** Services load their files from this checkout, and only when their container is created or started.

1. Update the checkout: `git fetch`, then `git merge --ff-only origin/main`. If Git refuses because of uncommitted edits, find out whose they are. Don't stash or discard them.
2. Find the changed stacks: compare the changed folders with `docker compose ls`, which lists the files that each running stack loads.
3. Recreate each one from its folder with `docker compose up -d --build --remove-orphans`, and the same `-f` files that `docker compose ls` lists. For a host bridge, use its `manage.sh`.
4. Restart a container whose mounted config file changed, because `up` doesn't notice that. For the gateway, that is `mcpx` after a change to `mcp.json` or `app.yaml`, and `mcpx-ssl-proxy` after one to `nginx.conf`.
5. Restart `mcpx` if the readme of the changed service asks for it. This cuts off every client for a moment, so do it once and last.
6. Check with a real request, such as a tool call from a client. A running container isn't proof.

Agents do this with the [`live-deploy`](https://github.com/bobthearsonist/ai-catalogue/blob/main/skills/live-deploy/SKILL.md) skill.

## Repo map

| Path | What |
| --- | --- |
| `mcps/` | The MCP servers and the mcpx gateway, one folder each |
| `gateways/` | Another gateway, which no client uses |
| `platform/` | Services around them: traffic analysis, monitoring, image updates |
| `clients/` | How each client connects |
| `.claude/skills/` | Skills about this repository |

## Links

- **Connect a client or an area agent:** [Client configuration](clients/readme.md)
- **See how the parts fit together:** [Architecture](docs/architecture.md)
- **Find a port or a web interface:** [Ports](docs/ports.md)
- **Change which tools a client sees, or add a server:** [mcpx](mcps/mcpx/readme.md)
- **Search code by structure:** [graphify](https://github.com/bobthearsonist/ai/blob/main/scripts/graphify/README.md)
- **See what clients send to the model:** [Context Lens](platform/context-lens/README.md)
- **Keep patches on a fork of an upstream project:** [Cherry-pick workflow](docs/context-lens-cherry-pick-workflow.md)
