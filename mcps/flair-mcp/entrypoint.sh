#!/bin/sh
# Load the Flair OAuth client credential from file secrets so it never appears in
# `docker inspect` or the compose environment, then hand over to mcp-proxy.
set -eu

read_secret() {
  if [ ! -s "/run/secrets/$1" ]; then
    echo "flair-mcp: /run/secrets/$1 is missing or empty" >&2
    exit 1
  fi
  tr -d '\r\n' < "/run/secrets/$1"
}

FLAIR_CLIENT_ID="$(read_secret flair_client_id)"
FLAIR_CLIENT_SECRET="$(read_secret flair_client_secret)"
export FLAIR_CLIENT_ID FLAIR_CLIENT_SECRET

# --pass-environment forwards the credential to the single child defined in servers.json.
# --allowed-host: mcp-proxy rejects any Host header but localhost (421 Invalid Host header),
# so the name mcpx uses to reach this container must be listed.
# --stateless: no session state here, so recreating this container never strands mcpx on a
# dead session (the backend pattern in mcps/mcpx/readme.md).
exec mcp-proxy \
  --pass-environment \
  --stateless \
  --host 0.0.0.0 \
  --port 7018 \
  --allowed-host flair-mcp \
  --allowed-host flair-mcp:7018 \
  --named-server-config /opt/flair-mcp/servers.json
