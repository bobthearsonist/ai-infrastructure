#!/bin/sh
# graphify-workspace-hook-start
# post-merge: reindex the WORKSPACE graph after a pull/merge.
#
# Fires after `git merge` (including the merge step of `git pull`). The default
# post-commit hook does NOT fire on a fast-forward or merge-commit pull, so
# pulled changes went un-indexed until now — this closes that gap.
#
# Arg $1 = squash flag: 1 if this was `merge --squash`, else 0.
# Correct changed-set is ORIG_HEAD..HEAD (spans ALL commits brought in by a
# multi-commit pull); HEAD~1..HEAD would miss all but the last.
#
# Source-of-truth: ~/.local/bin/graphify-post-merge-hook.sh

export PYTHONHASHSEED=0

_HOOK_DIR=$(dirname "$0")
if [ -f "$_HOOK_DIR/graphify-hook-lib.sh" ]; then
    GRAPHIFY_HOOK_LIB="$_HOOK_DIR/graphify-hook-lib.sh"
elif [ -f "$HOME/.local/bin/graphify-hook-lib.sh" ]; then
    GRAPHIFY_HOOK_LIB="$HOME/.local/bin/graphify-hook-lib.sh"
else
    exit 0
fi
export GRAPHIFY_HOOK_LIB
. "$GRAPHIFY_HOOK_LIB"

[ "${GRAPHIFY_SKIP_HOOK:-0}" = "1" ] && exit 0

# Compute changed set across the whole pulled range.
# ORIG_HEAD is set by merge/pull to the pre-merge HEAD.
if git rev-parse --verify -q ORIG_HEAD >/dev/null 2>&1; then
    CHANGED=$(git diff --name-only ORIG_HEAD HEAD 2>/dev/null)
else
    # No ORIG_HEAD (unusual) — fall back to last commit.
    CHANGED=$(git diff --name-only HEAD~1 HEAD 2>/dev/null || git diff --name-only HEAD 2>/dev/null)
fi
[ -z "$CHANGED" ] && exit 0

REPO_NAME=$(graphify_base_repo_name)
[ -z "$REPO_NAME" ] && exit 0

SCAN_ROOT=$(graphify_resolve_scan_root)
[ ! -d "$SCAN_ROOT" ] && exit 0
[ ! -d "$SCAN_ROOT/graphify-out" ] && exit 0
WORKSPACE="$SCAN_ROOT"

WORKSPACE_CHANGED=$(echo "$CHANGED" | sed "s|^|$REPO_NAME/|")
_NON_GRAPH=$(echo "$WORKSPACE_CHANGED" | grep -v "^$REPO_NAME/graphify-out/" | grep -v '^graphify-out/' || true)
[ -z "$_NON_GRAPH" ] && exit 0

# Only announce on a terminal. Git hooks inherit the caller's stdout, so when an
# agent runs git this line lands inside an unrelated tool result - one session
# collected 104 copies, up to 11 in a single result. The rebuild is still logged.
if [ -t 1 ]; then
  echo "[graphify-workspace] $REPO_NAME (post-merge): launching background rebuild (log: ${HOME}/.cache/graphify-workspace-rebuild.log)"
fi
# Hand over the FILTERED set. graphify-out/ holds this tool's own output —
# a graph.json of several hundred MB — and indexing it both wastes the
# rebuild and feeds the graph back into itself. _NON_GRAPH was already
# computed for the emptiness guard above but was not what got passed, so
# the loop guard this file describes was never actually in force.
graphify_launch_rebuild "$_NON_GRAPH" "$WORKSPACE"
# graphify-workspace-hook-end
