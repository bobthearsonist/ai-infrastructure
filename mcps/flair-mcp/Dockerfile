# Flair smart-vent MCP (github.com/bobthearsonist/flair-mcp) behind mcp-proxy, in its own
# container, the same way as mcps/paperless: the shared stdio-proxy would hand this OAuth
# secret to every child (--pass-environment) and fails all servers when one fails.
#
# The server runs in its stdio mode; mcp-proxy serves it to mcpx as SSE.

# --- build: compile the pinned commit -----------------------------------------------------
FROM node:24-alpine@sha256:deb5d6677935319519001805859a80efb24b45a7e9e291f574809f3b938eba6f AS build
RUN apk add --no-cache git
ARG FLAIR_MCP_REPO=https://github.com/bobthearsonist/flair-mcp.git
# Exact commit, not a branch. Renovate (renovate.json) watches the branch named below and
# lists a new commit on its dependency dashboard; review the diff before approving the bump.
# Keep FLAIR_MCP_REPO and packageName pointing at the same repository.
# renovate: packageName=https://github.com/bobthearsonist/flair-mcp branch=main
ARG FLAIR_MCP_COMMIT=df31fb488851879e93f2a9a65831e688e3532c34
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
FROM ghcr.io/sparfenyuk/mcp-proxy:v0.15.4@sha256:80e7d1c54519a1d3e2da2c14a3917869c6b97230207ea9a32fd8bbb5cfa5fe64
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
