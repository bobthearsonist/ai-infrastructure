#!/usr/bin/env bash
# Muse hook, every 5 seconds: keeps the listener running and wakes Muse for new messages.
set -euo pipefail
source "$HATCH_HOOK_RUNTIME"
payload="$(python3 "${MUSE_LISTENER_HOME:-$HOME/agent-comms/muse-listener}/store.py")"
if [ -n "$payload" ]; then
  wake "agent message or stopped listener" "$payload"
else
  silent "nothing new" '{}'
fi
