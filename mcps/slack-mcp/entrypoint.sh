#!/bin/sh
# Load the Slack bot token from a file secret so it never appears in `docker inspect` or the
# compose environment, then hand over to mcp-proxy.
set -eu

secret=/run/secrets/slack_bot_token
if [ ! -s "$secret" ]; then
  echo "slack-mcp: $secret is missing or empty" >&2
  exit 1
fi

SLACK_MCP_XOXB_TOKEN="$(tr -d '\r\n' < "$secret")"
export SLACK_MCP_XOXB_TOKEN

# --pass-environment forwards the token to both children in servers.json.
# --allowed-host: mcp-proxy rejects any Host header but localhost (421 Invalid Host header),
# so the name mcpx uses to reach this container must be listed.
# --stateless: no session state here, so recreating this container never strands mcpx on a
# dead session (the backend pattern in mcps/mcpx/readme.md).
exec mcp-proxy \
  --pass-environment \
  --stateless \
  --host 0.0.0.0 \
  --port 7019 \
  --allowed-host slack-mcp \
  --allowed-host slack-mcp:7019 \
  --named-server-config /opt/slack-mcp/servers.json
