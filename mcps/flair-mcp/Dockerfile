# Flair smart-vent MCP (github.com/bobthearsonist/flair-mcp) behind mcp-proxy, in its own
# container, the same way as mcps/paperless: the shared stdio-proxy would hand this OAuth
# secret to every child (--pass-environment) and fails all servers when one fails.
#
# The server runs in its stdio mode; mcp-proxy serves it to mcpx as SSE.

# --- build: compile the pinned commit -----------------------------------------------------
FROM node:24-alpine@sha256:0b019592717d952c939500c73f855a8441f7b6d0b9ad4b4cdcaf086c7de477c4 AS build
RUN apk add --no-cache git
ARG FLAIR_MCP_REPO=https://github.com/bobthearsonist/flair-mcp.git
# Exact commit, not a branch. Renovate (renovate.json) watches the branch named below and
# lists a new commit on its dependency dashboard; review the diff before approving the bump.
# Keep FLAIR_MCP_REPO and packageName pointing at the same repository.
# renovate: packageName=https://github.com/bobthearsonist/flair-mcp branch=feat/schedule-tools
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
# Same base image as mcps/paperless (v0.15.0). Renovate keeps the tag and digest current.
FROM ghcr.io/sparfenyuk/mcp-proxy:v0.15.0@sha256:ecbe838e41b3bbfaccc009b234d34bc285b8bf4479d143454e5a35cf41f646b2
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
