#!/usr/bin/env bash
# Manage claude-listener on a computer (launchd LaunchAgent). On a NAS it runs in a container
# instead; see readme.md.
set -euo pipefail

LABEL="com.bobthearsonist.claude-listener"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLIST_TEMPLATE="$HERE/${LABEL}.plist.template"
PLIST_DST="$HOME/Library/LaunchAgents/${LABEL}.plist"
DOMAIN="gui/$(id -u)"
CONFIG_DIR="$HOME/.config/claude-listener"
STATE="$CONFIG_DIR/state"
VENV="$HERE/.venv"
LOG="$HOME/Library/Logs/claude-listener.log"

usage() { echo "usage: $0 {install|uninstall|restart|status|logs [N]|run}"; exit 1; }

# Fails, naming every problem, unless the config is there and only this user can read the tokens.
check_files() {
  local name file mode failed=0
  for name in config.json slack_app_token slack_bot_token; do
    file="$CONFIG_DIR/$name"
    if [ ! -s "$file" ]; then
      echo "missing or empty: $file" >&2
      failed=1
    elif [ "$name" != config.json ]; then
      mode="$(/usr/bin/stat -L -f %Lp "$file")"   # not a GNU stat that may be first on PATH
      if [ "$mode" != 600 ] && [ "$mode" != 400 ]; then
        echo "others may read $file (mode $mode); run: chmod 600 '$file'" >&2
        failed=1
      fi
    fi
  done
  return "$failed"
}

make_venv() {
  local python="${PYTHON:-python3}"
  # Older versions can't read the date on which Claude's sign-in ends, so no reminder would come.
  if ! "$python" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    echo "$python is older than Python 3.11; choose another with PYTHON=/path/to/python3 $0 install" >&2
    return 1
  fi
  "$python" -m venv --clear "$VENV"
  "$VENV/bin/python" -m pip install --quiet --disable-pip-version-check \
    --require-hashes --only-binary :all: -r "$HERE/requirements.txt"
}

# launchd expands no variables, so the installed plist is rendered from the template.
render() {
  local claude
  # An absolute path, because launchd doesn't have the shell's PATH. `claude` updates itself
  # behind this path, so the link must not be resolved.
  claude="$(type -P claude)" || { echo "claude is not on your PATH" >&2; return 1; }
  mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
  sed -e "s|__HOME__|$HOME|g" -e "s|__HERE__|$HERE|g" -e "s|__CLAUDE_BIN__|$claude|g" \
    "$PLIST_TEMPLATE" > "$PLIST_DST"
  plutil -lint -s "$PLIST_DST"
}

unload() {
  launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  # bootout returns before launchd has removed the service; bootstrapping too early fails with
  # "Bootstrap failed: 5: Input/output error".
  for _ in $(seq 1 20); do
    launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1 || return 0
    sleep 0.5
  done
}

cmd="${1:-status}"
case "$cmd" in
  install)   # set up and start; run it again after an update, or after moving this folder
    check_files
    make_venv
    render
    unload
    launchctl bootstrap "$DOMAIN" "$PLIST_DST"
    echo "installed and started $LABEL; check it with: $0 status"
    ;;
  uninstall) # stop and remove; keeps the config, tokens and state
    unload
    rm -f "$PLIST_DST"
    rm -rf "$VENV"
    echo "removed $LABEL; kept $CONFIG_DIR"
    ;;
  restart)   # needed after changing config.json or a token
    check_files
    launchctl kickstart -k "$DOMAIN/$LABEL"
    echo "restarted $LABEL"
    ;;
  status)
    # Sessions on this computer need the place to announce their address.
    place="$(plutil -extract place raw -o - "$CONFIG_DIR/config.json" 2>/dev/null)" || place="unknown (check config.json)"
    echo "place: $place"
    launchctl print "$DOMAIN/$LABEL" 2>/dev/null \
      | grep -E "state =|pid =|last exit" || echo "agent: NOT loaded"
    # The listener touches this file for every frame it gets, unless Slack refuses the app. Slack
    # pings every few seconds.
    if [ -n "$(find "$STATE/alive" -mmin -3 2>/dev/null)" ]; then
      echo "slack: connected"
    else
      echo "slack: NOT connected for 3 minutes, or Slack refuses the app; see: $0 logs"
    fi
    ;;
  logs)
    tail -n "${2:-50}" "$LOG"
    ;;
  run)       # what launchd starts; also runs the listener in a terminal
    check_files
    mkdir -p "$STATE"
    chmod 700 "$STATE"
    export CONFIG_FILE="$CONFIG_DIR/config.json" STATE_DIR="$STATE"
    export SLACK_APP_TOKEN_FILE="$CONFIG_DIR/slack_app_token"
    export SLACK_BOT_TOKEN_FILE="$CONFIG_DIR/slack_bot_token"
    exec "$VENV/bin/python" "$HERE/listener.py"
    ;;
  *) usage ;;
esac
