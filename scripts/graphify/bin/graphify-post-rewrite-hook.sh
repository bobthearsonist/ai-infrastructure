#!/bin/sh
# graphify-workspace-hook-start
# post-rewrite: reindex the WORKSPACE graph after commits are rewritten
# (git rebase, git commit --amend).
#
# Arg $1 = the command that triggered it: "rebase" or "amend".
# STDIN = one line per rewritten commit: "<old-sha> <new-sha>" (amend prints one
# line; rebase prints one per replayed commit). We collect the NEW shas and diff
# the whole rewritten range so every touched file is reindexed.
#
# NOTE: The post-commit hook deliberately skips while a rebase is in progress
# (it detects rebase-merge/rebase-apply). post-rewrite runs AFTER the rebase
# finishes, so this is the correct single place to reindex a rebase.
#
# Source-of-truth: ~/.local/bin/graphify-post-rewrite-hook.sh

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

# Read old/new sha pairs from stdin, collect the new shas.
_NEW_SHAS=""
while read -r _old _new _rest; do
    [ -n "$_new" ] && _NEW_SHAS="$_NEW_SHAS $_new"
done

if [ -z "$_NEW_SHAS" ]; then
    exit 0
fi

# Diff each rewritten commit against its first parent, union the results.
# (Robust for both amend — single commit — and rebase — many commits.)
CHANGED=""
for _sha in $_NEW_SHAS; do
    _c=$(git diff --name-only "${_sha}^" "$_sha" 2>/dev/null || git diff-tree --no-commit-id --name-only -r "$_sha" 2>/dev/null)
    CHANGED="$CHANGED
$_c"
done
# Dedupe + drop blanks
CHANGED=$(printf '%s\n' "$CHANGED" | grep -v '^[[:space:]]*$' | sort -u)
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
  echo "[graphify-workspace] $REPO_NAME (post-rewrite/$1): launching background rebuild (log: ${HOME}/.cache/graphify-workspace-rebuild.log)"
fi
# Hand over the FILTERED set. graphify-out/ holds this tool's own output —
# a graph.json of several hundred MB — and indexing it both wastes the
# rebuild and feeds the graph back into itself. _NON_GRAPH was already
# computed for the emptiness guard above but was not what got passed, so
# the loop guard this file describes was never actually in force.
graphify_launch_rebuild "$_NON_GRAPH" "$WORKSPACE"
# graphify-workspace-hook-end
