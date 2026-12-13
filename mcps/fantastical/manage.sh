#!/usr/bin/env bash
# Manage the Fantastical MCP host bridge (launchd LaunchAgent).
# This is the host-process equivalent of `docker compose` for a containerized
# MCP — see the Rosetta table in readme.md.
set -euo pipefail

LABEL="com.bobthearsonist.fantastical-mcp"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLIST_SRC="$HERE/${LABEL}.plist"
PLIST_DST="$HOME/Library/LaunchAgents/${LABEL}.plist"
DOMAIN="gui/$(id -u)"
PORT="${FANTASTICAL_MCP_PORT:-7013}"
ERR_LOG="$HOME/Library/Logs/fantastical-mcp.err.log"

usage() { echo "usage: $0 {install|uninstall|start|stop|restart|reload|status|logs [N]|test}"; exit 1; }

cmd="${1:-status}"
case "$cmd" in
  install)   # symlink plist into LaunchAgents (repo stays source of truth)
    mkdir -p "$HOME/Library/LaunchAgents"
    ln -sf "$PLIST_SRC" "$PLIST_DST"
    echo "linked $PLIST_DST -> $PLIST_SRC"
    echo "next: $0 start"
    ;;
  uninstall) # stop + remove symlink
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    rm -f "$PLIST_DST"
    echo "unloaded + removed symlink"
    ;;
  start|load)        # ≈ compose up -d
    launchctl bootstrap "$DOMAIN" "$PLIST_DST"
    echo "bootstrapped $LABEL"
    ;;
  stop|unload)       # ≈ compose down
    launchctl bootout "$DOMAIN/$LABEL"
    echo "booted out $LABEL"
    ;;
  restart)           # ≈ compose restart (same plist; does NOT re-read it)
    launchctl kickstart -k "$DOMAIN/$LABEL"
    echo "kickstarted $LABEL"
    ;;
  reload)            # ≈ compose up -d after an edit: re-reads the plist
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    # bootout returns before launchd has removed the job; bootstrapping too
    # early fails with "5: Input/output error".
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
    printf 'health: '
    curl -s --max-time 3 "http://localhost:$PORT/healthz" || printf '(no response)'
    echo
    ;;
  logs)              # ≈ docker logs
    tail -n "${2:-50}" "$ERR_LOG"
    ;;
  test)              # REAL liveness probe: initialize + tools/list over SSE
    # Do NOT use /healthz as the pass condition. In supergateway 3.3.0 the
    # --healthEndpoint route is an unconditional `res.send('ok')` with no
    # reference to the child pool, so it returns ok even when the bridge is
    # dead. It reported healthy for 12 days straight (2026-09-07 -> 09-19)
    # while every SSE connection hung forever on an exhausted child pool.
    #
    # An `event: endpoint` line alone is not enough either: supergateway sends
    # it before the helper is involved. On 2026-12-13 this check passed while
    # every real client failed with "Server is already initialized". So run
    # the handshake a gateway runs and wait for the helper's tool list. This
    # is safe to repeat because helper-per-session.mjs restarts the helper on
    # each new initialize.
    #
    # Wait for the port first (absorbs npx cold start on a fresh boot).
    for _ in $(seq 1 20); do
      curl -s --max-time 2 "http://localhost:$PORT/healthz" >/dev/null 2>&1 && break
      sleep 1
    done
    sse_out="$(mktemp)"
    curl -sN --max-time 30 "http://127.0.0.1:$PORT/sse" >"$sse_out" 2>/dev/null &
    sse_pid=$!
    disown "$sse_pid" 2>/dev/null || true
    trap 'kill "$sse_pid" 2>/dev/null || true; rm -f "$sse_out"' EXIT
    wait_for() {  # wait_for <regex> <seconds>
      for _ in $(seq 1 $(($2 * 4))); do
        grep -qE "$1" "$sse_out" && return 0
        sleep 0.25
      done
      return 1
    }
    if ! wait_for '^event: endpoint' 8; then
      echo "FAIL :$PORT — no 'event: endpoint' on /sse."
      echo "  The child pool is probably exhausted (3.3.0 leaks a slot per"
      echo "  error-path disconnect and deadlocks once full). Recover with: $0 restart"
      exit 1
    fi
    wait_for '^data: ' 2 || true
    # The endpoint may be absolute (with --baseUrl) or relative; keep the path.
    endpoint="$(awk '/^event: endpoint/{getline; sub(/^data: /, ""); print; exit}' "$sse_out" \
      | tr -d '\r' | sed -E 's#^https?://[^/]+##')"
    post() {
      curl -s -o /dev/null --max-time 10 -H 'Content-Type: application/json' \
        -d "$1" "http://127.0.0.1:$PORT$endpoint"
    }
    post '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"manage.sh","version":"0"}}}'
    if ! wait_for '"id":1[,}]' 15; then
      echo "FAIL :$PORT — no answer to initialize. Recover with: $0 restart"
      exit 1
    fi
    if grep -q 'already initialized' "$sse_out"; then
      echo "FAIL :$PORT — 'Server is already initialized': a pool child was"
      echo "  reused without helper-per-session.mjs. Recover with: $0 restart"
      exit 1
    fi
    post '{"jsonrpc":"2.0","method":"notifications/initialized"}'
    post '{"jsonrpc":"2.0","id":2,"method":"tools/list"}'
    if wait_for '"inputSchema"' 20; then
      n="$(grep -o '"inputSchema"' "$sse_out" | wc -l | tr -d ' ')"
      echo "OK :$PORT (initialize + tools/list: $n tools)"
    else
      echo "FAIL :$PORT — initialize answered but tools/list did not."
      echo "  The helper is hung. Recover with: $0 restart"
      exit 1
    fi
    ;;
  *) usage ;;
esac
