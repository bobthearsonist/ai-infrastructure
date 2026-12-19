#!/usr/bin/env bash
# Manage the Fantastical MCP host bridge (launchd LaunchAgent).
# This is the host-process equivalent of `docker compose` for a containerized
# MCP — see the table in readme.md.
set -euo pipefail

LABEL="com.bobthearsonist.fantastical-mcp"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLIST_TEMPLATE="$HERE/${LABEL}.plist.template"
PLIST_DST="$HOME/Library/LaunchAgents/${LABEL}.plist"
DOMAIN="gui/$(id -u)"
PORT=7013
MCP_URL="http://127.0.0.1:$PORT/servers/fantastical/mcp"
ERR_LOG="$HOME/Library/Logs/fantastical-mcp.err.log"

usage() { echo "usage: $0 {install|uninstall|start|stop|restart|reload|status|logs [N]|test}"; exit 1; }

# launchd expands no variables, so the installed plist is rendered from the
# template with this user's home and this checkout's path. The destination is
# removed first: older installs left a symlink there, and writing through it
# would overwrite the template.
render() {
  mkdir -p "$HOME/Library/LaunchAgents"
  rm -f "$PLIST_DST"
  sed -e "s|__HOME__|$HOME|g" -e "s|__HERE__|$HERE|g" "$PLIST_TEMPLATE" > "$PLIST_DST"
  plutil -lint -s "$PLIST_DST"
}

cmd="${1:-status}"
case "$cmd" in
  install)   # render the plist into LaunchAgents; run from the checkout the agent should use
    render
    echo "rendered $PLIST_DST from $PLIST_TEMPLATE"
    echo "next: $0 start"
    ;;
  uninstall) # stop + remove the installed plist
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    rm -f "$PLIST_DST"
    echo "unloaded + removed $PLIST_DST"
    ;;
  start|load)        # ≈ compose up -d
    launchctl bootstrap "$DOMAIN" "$PLIST_DST"
    echo "bootstrapped $LABEL"
    ;;
  stop|unload)       # ≈ compose down
    launchctl bootout "$DOMAIN/$LABEL"
    echo "booted out $LABEL"
    ;;
  restart)           # ≈ compose restart (same plist)
    launchctl kickstart -k "$DOMAIN/$LABEL"
    echo "kickstarted $LABEL"
    ;;
  reload)            # ≈ compose up -d after a config change: re-renders and re-reads the plist
    render           # before bootout, so a bad template leaves the agent running
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    # bootout returns before launchd has removed the service; bootstrapping
    # too early fails with "Bootstrap failed: 5: Input/output error".
    for _ in $(seq 1 20); do
      launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1 || break
      sleep 0.5
    done
    launchctl bootstrap "$DOMAIN" "$PLIST_DST"
    echo "reloaded $LABEL"
    ;;
  status)            # ≈ docker ps + healthcheck
    launchctl print "$DOMAIN/$LABEL" 2>/dev/null \
      | grep -E "state =|pid =|program =|last exit" || echo "agent: NOT loaded"
    printf 'proxy: '
    curl -s --max-time 3 "http://127.0.0.1:$PORT/status" || printf '(no response)'
    echo
    ;;
  logs)              # ≈ docker logs
    tail -n "${2:-50}" "$ERR_LOG"
    ;;
  test)              # liveness: a real MCP request answered by the helper
    # /status only proves the proxy is up. A stateless server answers tools/list
    # without an initialize, so one POST exercises proxy + helper end to end.
    for _ in $(seq 1 30); do   # absorbs uvx cold start after a boot or reload
      curl -s --max-time 2 "http://127.0.0.1:$PORT/status" >/dev/null 2>&1 && break
      sleep 1
    done
    out="$(curl -s --max-time 15 \
      -H 'Content-Type: application/json' \
      -H 'Accept: application/json, text/event-stream' \
      -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}' \
      "$MCP_URL" || true)"
    # `|| true`: with pipefail, grep finding no tools would otherwise end the
    # script here under set -e, before the FAIL message.
    n="$(printf '%s' "$out" | grep -o '"name":"[A-Za-z]*"' | wc -l | tr -d ' ' || true)"
    if [ "${n:-0}" -gt 0 ]; then
      echo "OK :$PORT (tools/list: $n tools)"
    else
      echo "FAIL :$PORT — tools/list returned no tools. Check: $0 logs"
      exit 1
    fi
    ;;
  *) usage ;;
esac
