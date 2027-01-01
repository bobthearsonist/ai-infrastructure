# Ports

Every port of the stacks in this repository, and the web interfaces behind some of them. `Stack` is the compose project
that the port belongs to. Ports that only other containers reach are marked in **Notes**.

Most containers publish on `127.0.0.1` only. **These publish on every network interface,** so other devices can reach them
while they run: Langfuse (3100, 3101, 9190, 9191), Kapture (61822), browsermcp (7009), the standalone hass-mcp (7010) and
the Context Lens development server (5175).

| Port | Protocol | Service | Stack | Notes |
| ----:| -------- | ------- | ----- | ----- |
| 80 | HTTP | reverse-proxy | reverse-proxy | Names such as `<service>.localhost` |
| 3000 | HTTP | Grafana | observability | Dashboards (admin/admin) |
| 3100 | HTTP | Langfuse | langfuse | LLM observability UI |
| 3100 | Prometheus | mcpx | mcpx | Metrics (remapped from container :3000) — **conflicts with Langfuse :3100** |
| 3101 | HTTP | langfuse-mcp-proxy | langfuse | MCP auth proxy for agentgateway |
| 3443 | HTTPS | nginx-proxy | agentgateway | TLS-wrapped MCP + SSE |
| 3847 | HTTP/MCP | agentgateway | agentgateway | MCP endpoint; no client uses it |
| 3927 | WebSocket | adb-proxy | adb-mcp | Bridge to the Photoshop plugin |
| 4040 | HTTP | context-lens | context-lens | Reverse proxy (clients set `ANTHROPIC_BASE_URL`) |
| 4041 | HTTP | context-lens | context-lens | Web UI + ingest API |
| 4317 | gRPC | OTel Collector | observability | OTLP (internal, Docker network) |
| 4318 | HTTP | OTel Collector | observability | OTLP (internal, Docker network) |
| 5175 | HTTP | context-lens | context-lens | Vite dev server (dev mode only, remapped from 5173) |
| 5433 | PostgreSQL | langfuse-postgres | langfuse | Langfuse's database |
| 5443 | HTTPS | nginx-ssl | mcpx | Dashboard over TLS. Doesn't work: its address isn't allowed |
| 6333 | HTTP | qdrant | qdrant-mcp | Vector DB REST API |
| 6334 | gRPC | qdrant | qdrant-mcp | Vector DB gRPC API |
| 7007 | SSE/MCP | playwright | shared MCP | Standalone container (`mcps/playwright/`) |
| 7008 | HTTP/MCP | context7 | shared MCP | Library documentation MCP |
| 7009 | SSE/MCP | browsermcp | shared MCP | Browser automation — available |
| 7010 | HTTP | hass-mcp | shared MCP | Home Assistant MCP — available |
| 7011 | SSE/MCP | browser-use | shared MCP | AI browser automation |
| 7012 | SSE/MCP | monarch-money | shared MCP | Personal finance MCP (cookie-auth fork) |
| 7013 | MCP (streamable HTTP, loopback) | fantastical | host bridge | Calendar — LaunchAgent on the host, not a container |
| 7014 | SSE/MCP | amazon-orders | host bridge | Amazon order history — LaunchAgent on the host, not a container |
| 7015 | SSE/MCP | paperless | shared MCP | Document archive MCP (read-only exposure) |
| 7016 | SSE/MCP | playwright-personal | neko | Signed-in browser for agents (loopback) |
| 7017 | SSE/MCP | playwright-chrome | host bridge | Your everyday Chrome (loopback) — runs on the host, not a container |
| 7018 | HTTP/MCP | flair-mcp | shared MCP | Flair vents; **internal only** |
| 7019 | HTTP/MCP | slack-mcp | shared MCP | Agents' Slack workspace; **internal only** |
| 7020 | HTTP | qdrant-mcp | qdrant-mcp | Semantic search MCP |
| 7021 | HTTP/MCP | downloads-personal | neko | Files the signed-in browser downloaded (loopback) |
| 7022 | HTTP/MCP | shopping | shopping | Product search and prices (loopback) |
| 7030 | HTTP | stdio-proxy | per-gateway | **Internal only** — stdio→SSE bridge inside each gateway stack |
| 7040 | HTTP | memory | shared MCP | Knowledge graph MCP (singleton) |
| 8091 | HTTP | chromium-personal | neko | Viewer of the signed-in browser |
| 8889 | Prometheus | OTel Collector | observability | Span metrics (internal) |
| 9000 | HTTP/MCP | nginx-ssl | mcpx | **The MCP endpoint.** Checks the key and passes calls on to mcpx |
| 9001 | HTTP | mcpx | mcpx | Internal webserver |
| 9090 | HTTP | Prometheus | observability | Metrics UI & API |
| 9190 | HTTP | Langfuse MinIO | langfuse | S3-compatible object storage |
| 9191 | HTTP | Langfuse MinIO | langfuse | Console of the object storage |
| 9222 | CDP | nginx-ssl | mcpx | Reverse proxy → host Chrome :9222 |
| 9223 | CDP | nginx-proxy | agentgateway | Reverse proxy → host Chrome :9222 |
| 9443 | HTTPS | nginx-ssl | mcpx | TLS-wrapped MCP + SSE |
| 15001 | HTTP | agentgateway | agentgateway | Admin UI (playground & config; internal :15000) |
| 15020 | Prometheus | agentgateway | agentgateway | Metrics endpoint |
| 15173 | HTTP | mcpx | mcpx | Control Plane dashboard, off by default |
| 15443 | HTTPS | nginx-proxy | agentgateway | TLS-wrapped Admin UI |
| 16686 | HTTP | Jaeger | observability | Trace visualization UI |
| 18080 | HTTP | mitmproxy | context-lens | HTTPS forward proxy (Copilot, Codex, etc.); `MITMPROXY_PORT` |
| 61822 | WebSocket | kapture-server | shared MCP | Chrome-extension bridge (standalone container) |

## Web interfaces

| Service | URL |
| --- | --- |
| mcpx dashboard, off by default | `http://127.0.0.1:15173/dashboard`: see [mcpx, Security](../mcps/mcpx/readme.md#security) |
| Context Lens | `http://localhost:4041` |
| Grafana | `http://localhost:3000` (admin/admin) |
| Prometheus | `http://localhost:9090` |
| Jaeger | `http://localhost:16686` |
| Langfuse | `http://localhost:3100` (create an account on the first visit) |
