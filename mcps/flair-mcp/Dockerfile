# Flair smart-vent MCP (github.com/bobthearsonist/flair-mcp) behind mcp-proxy, in its own
# container, the same way as mcps/paperless: the shared stdio-proxy would hand this OAuth
# secret to every child (--pass-environment) and fails all servers when one fails.
#
# The server runs in its stdio mode; mcp-proxy serves it to mcpx as SSE.

# --- build: compile the pinned commit -----------------------------------------------------
FROM node:24-alpine AS build
RUN apk add --no-cache git
ARG FLAIR_MCP_REPO=https://github.com/bobthearsonist/flair-mcp.git
# Exact commit, not a branch: bump deliberately after reviewing the upstream diff.
ARG FLAIR_MCP_COMMIT=a41005753bd9990dc31ca0cbad9c84956b3994ba
WORKDIR /src
RUN git init -q . \
 && git remote add origin "$FLAIR_MCP_REPO" \
 && git fetch -q --depth 1 origin "$FLAIR_MCP_COMMIT" \
 && git checkout -q FETCH_HEAD
# Lifecycle scripts are disabled: nothing here needs one, and the runtime image holds a secret.
RUN npm ci --ignore-scripts --no-audit --no-fund \
 && npm run build \
 && npm prune --omit=dev --ignore-scripts

# --- runtime ------------------------------------------------------------------------------
# Same pinned base as mcps/paperless. Bump with:
#   docker pull ghcr.io/sparfenyuk/mcp-proxy:latest
#   docker image inspect ghcr.io/sparfenyuk/mcp-proxy:latest --format '{{index .RepoDigests 0}}'
FROM ghcr.io/sparfenyuk/mcp-proxy@sha256:ecbe838e41b3bbfaccc009b234d34bc285b8bf4479d143454e5a35cf41f646b2
RUN apk add --no-cache nodejs

WORKDIR /opt/flair-mcp
COPY --from=build /src/package.json ./
COPY --from=build /src/node_modules ./node_modules
COPY --from=build /src/dist ./dist
COPY servers.json entrypoint.sh ./
RUN chmod 0555 entrypoint.sh \
 && addgroup -S mcp && adduser -S -G mcp -H -s /sbin/nologin mcp

USER mcp
EXPOSE 7018
ENTRYPOINT ["/opt/flair-mcp/entrypoint.sh"]
