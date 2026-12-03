#!/bin/sh
# Install the graphify workspace hooks from this folder.
#
# Usage: sh install.sh [--dry-run] [--bin DIR] [--scan-root DIR] [--no-ignore]
#
#   --bin DIR        install the scripts here (default ~/.local/bin); the
#                    dispatcher goes to DIR/githooks, which a repo's
#                    core.hooksPath (local or global) must name to run them
#   --scan-root DIR  workspace whose .graphifyignore to render (default: the
#                    scan root graphify-hook-lib.sh resolves)
#   --no-ignore      leave the workspace .graphifyignore alone
#   --dry-run        show what would change and change nothing
#
# 1. Copies bin/* to DIR, and bin/githooks/graphify-hook-dispatch.source to
#    DIR/githooks under the name of every git event it serves.
# 2. Renders <scan root>/.graphifyignore: workspace.graphifyignore outside the
#    managed block, and the managed block regenerated for this machine. Hand
#    edits to the live file outside the block are replaced, and it says so.
#
# Every file it replaces is first copied to
# ~/.cache/graphify-install-backup/<time>/. Files are copied, not linked:
# Windows symlinks need admin rights or Developer Mode.

set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
# The git events the dispatcher serves; each gets a byte-identical copy.
EVENTS="post-checkout post-commit post-merge post-rewrite pre-commit"

DEST="$HOME/.local/bin"
SCAN_ROOT=""
DRY=0
IGNORE=1
while [ $# -gt 0 ]; do
    case "$1" in
        --bin) DEST=$2; shift 2 ;;
        --scan-root) SCAN_ROOT=$2; shift 2 ;;
        --no-ignore) IGNORE=0; shift ;;
        --dry-run) DRY=1; shift ;;
        -h|--help) sed -n '2,/^$/s/^# \{0,1\}//p' "$0"; exit 0 ;;
        *) echo "install.sh: unknown option $1" >&2; exit 2 ;;
    esac
done

BACKUP="$HOME/.cache/graphify-install-backup/$(date +%Y%m%d-%H%M%S)"
CHANGED=0

# Paths handed to a native (Windows) Python must not be MSYS-only paths.
native() {
    if command -v cygpath >/dev/null 2>&1; then cygpath -m "$1"; else echo "$1"; fi
}

# install_file <src> <dest-relative-to-DEST>
install_file() {
    _dst="$DEST/$2"
    if [ -f "$_dst" ] && cmp -s "$1" "$_dst"; then
        return 0
    fi
    CHANGED=$((CHANGED + 1))
    if [ -f "$_dst" ]; then echo "  update  $_dst"; else echo "  add     $_dst"; fi
    [ "$DRY" = 1 ] && return 0
    if [ -f "$_dst" ]; then
        mkdir -p "$(dirname "$BACKUP/bin/$2")"
        cp -p "$_dst" "$BACKUP/bin/$2"
    fi
    mkdir -p "$(dirname "$_dst")"
    # Copy beside the target, then rename over it, so a hook that fires
    # during the install never reads a half-written script.
    cp "$1" "$_dst.install.$$"
    chmod +x "$_dst.install.$$"
    mv -f "$_dst.install.$$" "$_dst"
}

echo "graphify hooks -> $DEST"
# The library first and the dispatcher last: a hook that fires part-way
# through then runs old hooks against the new library, which at worst skips
# one rebuild, rather than new hooks against an old library.
install_file "$HERE/bin/graphify-hook-lib.sh" graphify-hook-lib.sh
for _f in "$HERE"/bin/*; do
    [ -f "$_f" ] || continue
    _n=$(basename "$_f")
    [ "$_n" = graphify-hook-lib.sh ] && continue
    install_file "$_f" "$_n"
done
install_file "$HERE/bin/githooks/graphify-hook-dispatch.source" githooks/graphify-hook-dispatch.source
for _e in $EVENTS; do
    install_file "$HERE/bin/githooks/graphify-hook-dispatch.source" "githooks/$_e"
done

echo "  repos run these hooks when their core.hooksPath (local or global) is $(native "$DEST/githooks")"
_hp=$(git config --global --get core.hooksPath 2>/dev/null || true)
if [ -n "$_hp" ] && [ "$(cd "$_hp" 2>/dev/null && pwd -P)" != "$(cd "$DEST/githooks" 2>/dev/null && pwd -P)" ]; then
    echo "  note: the global core.hooksPath is $_hp, so repos without their own setting run that instead"
fi

if [ "$IGNORE" = 1 ]; then
    # shellcheck source=bin/graphify-hook-lib.sh
    . "$HERE/bin/graphify-hook-lib.sh"
    [ -n "$SCAN_ROOT" ] || SCAN_ROOT=$(graphify_resolve_scan_root)
    LIVE="$SCAN_ROOT/.graphifyignore"
    echo "workspace allowlist -> $LIVE"

    # The regenerator needs only the standard library, so any Python 3 does.
    # PY is one word, so a path with spaces stays whole; the launcher's version
    # flag, when py is the one found, goes in PY_ARG.
    PY=$(graphify_detect_python 2>/dev/null) || PY=""
    PY_ARG=""
    if [ -z "$PY" ]; then
        if python -c "import sys" >/dev/null 2>&1; then PY=python
        elif py -3 -c "import sys" >/dev/null 2>&1; then PY=py; PY_ARG=-3
        elif python3 -c "import sys" >/dev/null 2>&1; then PY=python3
        fi
    fi
    run_py() {
        if [ -n "$PY_ARG" ]; then "$PY" "$PY_ARG" "$@"; else "$PY" "$@"; fi
    }
    if [ -z "$PY" ]; then
        echo "install.sh: no Python found to render $LIVE" >&2
        exit 1
    fi
    REGEN=$(native "$HERE/bin/graphify-worktree-list.py")
    TEMPLATE=$(native "$HERE/workspace.graphifyignore")

    # Everything outside the managed block comes from the template, so a hand
    # edit made to the live file there does not survive an install. Say so
    # before it happens; the diff below shows the lines.
    outside_block() {
        tr -d '\r' < "$1" | sed '/^# --- BEGIN managed worktrees/,/^# --- END managed worktrees ---/d'
    }
    if [ -f "$LIVE" ] && [ "$(outside_block "$LIVE")" != "$(outside_block "$HERE/workspace.graphifyignore")" ]; then
        if [ "$DRY" = 1 ]; then _verb="would replace"; else _verb="replaces"; fi
        echo "  note: $LIVE differs from workspace.graphifyignore outside the managed block;"
        echo "        install $_verb those lines with the template's (the old file is backed up)"
    fi

    if [ "$DRY" = 1 ]; then
        _out=$(mktemp "${TMPDIR:-/tmp}/graphifyignore.XXXXXX")
        # Also when the install is interrupted, a reader closing the pipe included.
        trap 'rm -f "$_out"' EXIT
        _src=$LIVE
        [ -f "$_src" ] || _src="$HERE/workspace.graphifyignore"
        run_py -I -X utf8 "$REGEN" --write --quiet --scan-root "$(native "$SCAN_ROOT")" \
            --ignore-file "$(native "$_src")" --template "$TEMPLATE" --output "$(native "$_out")"
        if [ ! -f "$LIVE" ]; then
            CHANGED=$((CHANGED + 1))
            echo "  add     $LIVE:"
            cat "$_out"
        elif cmp -s "$LIVE" "$_out"; then
            echo "  unchanged"
        else
            CHANGED=$((CHANGED + 1))
            diff -u "$LIVE" "$_out" || true
        fi
        rm -f "$_out"
    else
        if [ -f "$LIVE" ]; then
            mkdir -p "$BACKUP"
            cp -p "$LIVE" "$BACKUP/.graphifyignore"
        else
            cp "$HERE/workspace.graphifyignore" "$LIVE"
        fi
        # Written in place by the regenerator: atomic, and it leaves the
        # change marker the next rebuild needs when the managed block moves.
        run_py -I -X utf8 "$REGEN" --write --quiet --scan-root "$(native "$SCAN_ROOT")" --template "$TEMPLATE"
        if [ -f "$BACKUP/.graphifyignore" ] && cmp -s "$BACKUP/.graphifyignore" "$LIVE"; then
            rm -f "$BACKUP/.graphifyignore"
            echo "  unchanged"
        else
            CHANGED=$((CHANGED + 1))
            diff -u "$BACKUP/.graphifyignore" "$LIVE" 2>/dev/null || true
        fi
    fi
fi

rmdir "$BACKUP" 2>/dev/null || true
if [ "$DRY" = 1 ]; then
    echo "dry run: $CHANGED file(s) would change"
elif [ "$CHANGED" -gt 0 ] && [ -d "$BACKUP" ]; then
    echo "$CHANGED file(s) changed; replaced files are in $(native "$BACKUP")"
else
    echo "$CHANGED file(s) changed"
fi
