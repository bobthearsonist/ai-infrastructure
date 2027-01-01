# TODO

Tracking outstanding work, in roughly decreasing order of architectural weight.

---

## Architecture Plans

Major proposed changes with detailed plan docs in `docs/`. Each plan has an explicit trigger condition — don't act until the trigger fires.

- [ ] **[`docker-proxy`: second router for containerized MCPs](docs/docker-proxy-plan.md)**
  Build trigger: first MCP that genuinely needs Docker (browser sandboxing, native deps, hard isolation) and that isn't available via PyPI/npm. Mirrors `stdio-proxy` with `docker-cli` + `docker.sock` scoped to one container.

- [ ] **[Single shared `stdio-proxy` refactor](docs/single-shared-stdio-proxy-plan.md)**
  Build trigger: a third gateway joins OR duplication starts causing visible pain (HA rate-limiting from N copies of `uvx hass-mcp`, memory pressure, etc.). Eliminates the per-gateway `include:` pattern in favor of a single shared platform stack.

---

## Deferred Work From Recent Sessions

- [ ] **Re-enable `browser-use` in `mcps/mcpx/mcp.json`** when it becomes useful again. Before doing the work, check whether the upstream has a PyPI/npm package — same recipe we used for hass-mcp (`uvx hass-mcp` entry in `stdio-proxy/servers.home.json`). If genuinely Docker-only, that's the trigger for the `docker-proxy` plan above.

- [ ] **Autoheal sidecar** for any future Pattern A MCPs (docker-in-docker via `mcp-proxy`). Not needed for the current stack (all hosts are uvx/npx Pattern B now). See memory `reference_mcp_proxy_zombie_bug` for context. Stub deferred indefinitely; revisit only if `browser-use` comes back as Pattern A.

- [ ] **Retire `mcps/hass-mcp/`** standalone stack directory. Stack was brought down 2026-05-13 but the directory and `.env` are still on disk. Delete after the uvx-based migration has run for a week without regression.

---

## Conventions

- [ ] **Extend the per-machine config-override pattern to agentgateway.** `mcps/stdio-proxy` (`SERVERS_CONFIG`) and `mcps/mcpx` (`MCP_CONFIG`, `APP_CONFIG`) select a gitignored `<name>.<machine>.<ext>` file through `.env`. `gateways/agentgateway/config.yaml` is still hardcoded as `./config.yaml`.

---

## Operations

- [ ] Create an `ai-infrastructure` skill (in `~/AI/skills/` or in this repo) that documents all services, ports, startup commands, and dependencies so AI agents know what infrastructure is available when setting up machines or debugging connectivity issues.
- [ ] Fix langfuse-prompts MCP backend - Langfuse stack (:3101) not running; agentgateway fails to initialize when this upstream is unreachable. Need to either ensure langfuse starts with the gateway or handle gracefully.
- [ ] Fix obsidian MCP backend - Obsidian semantic plugin (:3001) not running; same issue as langfuse. Need to either auto-start or make the gateway tolerant of missing optional backends.
- [ ] Evaluate using agentgateway's native TLS instead of nginx-proxy for HTTPS termination
- [ ] Configure Playwright MCP with CDP proxy (nginx-proxy on 9223 needed for browser-use MCPs to connect to host Chrome)
- [ ] Recreate remaining containers with Watchtower labels (agentgateway, playwright, qdrant, observability stack) — labels added to compose files but containers need `docker compose up -d --force-recreate` to pick them up

---

## Smaller Cleanups

- [ ] Remove obsolete `version: '3.9'` field from `mcps/playwright/docker-compose.yml`. Compose warns: *"the attribute `version` is obsolete, it will be ignored, please remove it to avoid potential confusion"*. Check other compose files for the same.

---

## Done Recently (Reference)

For context on recent architectural decisions and their evidence base:

- 2026-05-13 — mcpx upgraded to `:latest` (was pinned to `:stable` for 6 months due to a different mcpx-side bug we'd misdiagnosed; root cause was actually upstream proxy zombies).
- 2026-05-13 — `hass-mcp` migrated from docker-in-docker (`mcps/hass-mcp/` stack) to `uvx hass-mcp` via `stdio-proxy/servers.home.json`. Validated the "check upstream PyPI/npm before assuming Docker" rule.
- 2026-05-13 — Per-gateway alias rule established for `stdio-proxy` (see memory `reference_mcp_router_architecture`). Resolves cross-stack DNS collision on `ai-shared`.
- 2026-05-13 — Photoshop URL fixed (`host.docker.internal:7030` was never reachable; should have been `mcpx-stdio-proxy:7030`).
- 2026-05-13 — Playwright `--allowed-hosts '*'` flag added; routes via `mcp_playwright:7007` direct on ai-shared instead of through host port-forward.

---

## See Also

- `docs/` — full plan docs and architecture notes.
- Memory: `reference_mcp_router_architecture`, `reference_mcp_proxy_zombie_bug` — empirical learnings cited by the plans above.
