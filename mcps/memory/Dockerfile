# Memory MCP Server - Dedicated stateful container
# Single instance shared by all gateway stacks
#
# Pinned, like the server below: an unpinned base changes the proxy and Node.js
# on any rebuild.
FROM ghcr.io/sparfenyuk/mcp-proxy:v0.11.0

# Install Node.js for the MCP server
RUN apk add --no-cache nodejs npm

# Pin the server at BUILD time instead of resolving `npx -y ...` at every
# container start, so an upstream release never lands unannounced.
# Gateways send overlapping calls, so the server must queue its writes; some
# releases don't, and lose writes they confirmed. Run
# tests/test_overlapping_writes.py before changing the version.
# --engine-strict fails the build if the base image's Node.js is too old.
ARG SERVER_MEMORY_VERSION=2.2.4
RUN npm install -g --engine-strict @modelcontextprotocol/server-memory@${SERVER_MEMORY_VERSION}

# Copy server configuration (compose also bind-mounts this read-only)
COPY servers.json /config/servers.json

# Expose the proxy port
EXPOSE 7040

# Run mcp-proxy with named server config
ENTRYPOINT ["mcp-proxy"]
CMD ["--pass-environment", "--host", "0.0.0.0", "--port", "7040", "--named-server-config", "/config/servers.json", "--debug"]
