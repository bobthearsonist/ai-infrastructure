# Architecture

How the containers and bridges fit together, and what happens to a tool call.
[The README](../README.md#core-requirements) lists what the system must do.

## What runs

```mermaid
%%{init: {"theme": "neutral"}}%%
graph TB
  clients["AI clients"]:::outside
  nginx["nginx<br/>checks the key"]:::ours
  mcpx["mcpx<br/>picks the tools"]:::ours
  stdio["stdio-proxy<br/>Home Assistant, Photoshop"]:::ours
  shared["Servers on ai-shared<br/>memory, search, documents,<br/>messages, library docs"]:::ours
  apart["Servers kept apart<br/>browsers, shopping"]:::ours
  host["Bridges on the host<br/>calendar, orders, your Chrome"]:::ours
  qdrant[("Qdrant<br/>index of notes and code")]:::ours
  watchers["Watchers"]:::ours
  files["Your notes and repositories"]:::outside
  clients -->|"HTTP, port 9000"| nginx
  nginx -->|"calls with a valid key"| mcpx
  mcpx -->|"HTTP or SSE"| stdio
  mcpx -->|"HTTP or SSE"| shared
  mcpx -->|"HTTP or SSE"| apart
  mcpx -->|"HTTP or SSE"| host
  shared -->|"searches"| qdrant
  files -->|"changes"| watchers
  watchers -->|"index entries"| qdrant
  classDef ours fill:#dcebfb,stroke:#1f5fa8,stroke-width:2px,color:#0d2743
  classDef outside fill:#f3f5f7,stroke:#8a949e,color:#22272c
```

*D1. What runs, and what each part talks to. Blue is this repository, grey is outside it.*

nginx, mcpx and stdio-proxy are one stack, in `mcps/mcpx/`. mcpx reaches some servers by their name on `ai-shared`, and
the others through the host: `mcp.json` has each address.

 Left out, because no tool call passes through them: [Context Lens](../platform/context-lens/README.md), which records
what clients send to the model, [monitoring](../platform/observability/readme.md), and
[image updates](../platform/watchtower/readme.md). [agentgateway](../gateways/agentgateway/readme.md) could take the
place of the mcpx stack, and no client uses it.

## What happens to a tool call

```mermaid
%%{init: {"theme": "neutral"}}%%
sequenceDiagram
  autonumber
  participant C as Client
  participant N as nginx
  participant M as mcpx
  participant S as MCP server
  rect rgb(227, 244, 231)
    C->>N: call, with the key and the client's tag
    N->>M: pass it on
    Note over M: app.yaml allows it<br/>for this tag
    M->>S: the call, over mcpx's own connection
    S-->>C: the result, the same way back
  end
  rect rgb(253, 228, 226)
    C->>N: call without the key
    N-->>C: 401
    C->>M: list the tools, through nginx
    M-->>C: only the allowed ones, with no word about the rest
  end
```

*D2. A tool call that works, in green, and what you see when it can't, in red.*

- **A missing tool looks like a tool that doesn't exist.** When a healthy server shows no tools, look at `app.yaml` first:
  [mcpx, Operational notes](../mcps/mcpx/readme.md#operational-notes).
- **All clients share one connection to each server.** Two agents that use the same browser server therefore share its
  current tab.

## Networks

| Network | Who is on it | Why |
| --- | --- | --- |
| `ai-shared` | mcpx and most servers, search, monitoring | The gateway reaches servers by name |
| `mcpx_default` | The mcpx stack | Its stdio-proxy has the same service name as the one of agentgateway. Each stays on its own network, so that names don't clash |
| One for each server kept apart | Browsers, shopping | They show or read text from strangers |
| `langfuse-internal`, `context-lens_default` | The parts of one stack | Nothing else needs them |

**What renders or reads untrusted content never joins `ai-shared`.** From there it could reach mcpx without passing nginx,
and with it every credential: [mcpx, Security](../mcps/mcpx/readme.md#security).

## Bridges on the host

Some servers need what only the signed-in desktop of a Mac has, such as calendar access or a browser sign-in. They run as
LaunchAgents instead of containers, belong to that one machine, and keep their state in its user's home folder.

- Start, stop and test them with `mcps/<name>/manage.sh`, not with Docker.
- `/healthz` and `/status` say only that the bridge is up. `manage.sh test` makes a real request.

[mcpx, Backend pattern](../mcps/mcpx/readme.md#backend-pattern) says how to build a new one.
