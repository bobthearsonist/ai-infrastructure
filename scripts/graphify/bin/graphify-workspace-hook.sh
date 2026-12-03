#!/bin/sh
# graphify-workspace-hook-start
# Auto-rebuilds the WORKSPACE knowledge graph after each commit/checkout.
# Replaces the default graphify hook (which rebuilds a per-repo graph)
# with workspace-targeted rebuild — preserves cross-repo edges.
#
# Workspace location: read from ~/ai/local.yaml graphify.scan_root
#   (typically a symlink/junction directory; falls back to /c/Repositories)
# Source-of-truth path: ~/.local/bin/graphify-workspace-hook.sh
# Installed across all Profisee canonical repos as post-commit + post-checkout.
#
# Shared logic (base-repo-name, lock, python detect, rebuild launch) lives in
# graphify-hook-lib.sh, installed as a sibling copy in .git/hooks/.

export PYTHONHASHSEED=0

# --- which hook are we? ------------------------------------------------------
# This one file is installed as BOTH post-commit and post-checkout, and the two
# roles need different changed-file ranges. Git calls post-checkout with three
# arguments (prev-HEAD, new-HEAD, and a flag that is 1 for a branch switch and 0
# for a file checkout) and post-commit with none, so the arguments identify the
# role without depending on the installed filename. Captured up front, before
# anything is sourced, so the positional parameters cannot be disturbed.
if [ "$#" -ge 3 ]; then
    HOOK_ROLE=post-checkout
    CHECKOUT_PREV_HEAD=$1
    CHECKOUT_NEW_HEAD=$2
    CHECKOUT_BRANCH_SWITCH=$3
else
    HOOK_ROLE=post-commit
fi

# --- locate + source the shared lib ----------------------------------------
_HOOK_DIR=$(dirname "$0")
if [ -f "$_HOOK_DIR/graphify-hook-lib.sh" ]; then
    GRAPHIFY_HOOK_LIB="$_HOOK_DIR/graphify-hook-lib.sh"
elif [ -f "$HOME/.local/bin/graphify-hook-lib.sh" ]; then
    GRAPHIFY_HOOK_LIB="$HOME/.local/bin/graphify-hook-lib.sh"
else
    echo "[graphify-workspace] missing graphify-hook-lib.sh; skipping" >&2
    exit 0
fi
export GRAPHIFY_HOOK_LIB
. "$GRAPHIFY_HOOK_LIB"

# Skip during rebase/merge/cherry-pick — git is mid-operation, hooks shouldn't block
GIT_DIR=$(git rev-parse --git-dir 2>/dev/null)
[ -d "$GIT_DIR/rebase-merge" ] && exit 0
[ -d "$GIT_DIR/rebase-apply" ] && exit 0
[ -f "$GIT_DIR/MERGE_HEAD" ] && exit 0
[ -f "$GIT_DIR/CHERRY_PICK_HEAD" ] && exit 0

[ "${GRAPHIFY_SKIP_HOOK:-0}" = "1" ] && exit 0

if [ "$HOOK_ROLE" = "post-checkout" ]; then
    # A file checkout (`git checkout -- some/file`) rewrites the working tree
    # without moving HEAD. Nothing entered history, so rebuilding the whole
    # workspace graph here is pure waste.
    if [ "$CHECKOUT_BRANCH_SWITCH" != "1" ]; then
        exit 0
    fi
    # Diff the two HEADs: that is exactly the set of files the checkout wrote to
    # or removed from the working tree. HEAD~1..HEAD would instead describe the
    # newest commit on the branch just entered, which has nothing to do with what
    # moved on disk — the files that actually changed would never be reindexed and
    # the graph would silently drift away from the tree.
    # An unborn prev-HEAD (fresh clone, `git worktree add`) makes this diff fail
    # and yields an empty set; that is intended, initial indexing is a manual
    # one-shot just like the missing-graphify-out case below.
    CHANGED=$(git diff --name-only "$CHECKOUT_PREV_HEAD" "$CHECKOUT_NEW_HEAD" 2>/dev/null)
else
    CHANGED=$(git diff --name-only HEAD~1 HEAD 2>/dev/null || git diff --name-only HEAD 2>/dev/null)
fi
[ -z "$CHANGED" ] && exit 0

# Canonical repo name (worktree-safe): common-git-dir parent, NOT worktree toplevel.
REPO_NAME=$(graphify_base_repo_name)
[ -z "$REPO_NAME" ] && exit 0

SCAN_ROOT=$(graphify_resolve_scan_root)

# No scan root? Nothing to do — skip silently
[ ! -d "$SCAN_ROOT" ] && exit 0
# No graph yet at scan_root/graphify-out (could be junctioned elsewhere)? Skip —
# initial build is a manual one-shot.
[ ! -d "$SCAN_ROOT/graphify-out" ] && exit 0

WORKSPACE="$SCAN_ROOT"

# Prefix each changed path with the canonical repo name so they're workspace-relative
# (workspace graph paths look like "matching/Services.../File.cs")
WORKSPACE_CHANGED=$(echo "$CHANGED" | sed "s|^|$REPO_NAME/|")

# Filter out graphify-out/ changes to avoid rebuild loops
_NON_GRAPH=$(echo "$WORKSPACE_CHANGED" | grep -v "^$REPO_NAME/graphify-out/" | grep -v '^graphify-out/' || true)
[ -z "$_NON_GRAPH" ] && exit 0

# Only announce on a terminal. Git hooks inherit the caller's stdout, so when an
# agent runs git this line lands inside an unrelated tool result - one session
# collected 104 copies, up to 11 in a single result. The rebuild is still logged.
if [ -t 1 ]; then
  echo "[graphify-workspace] $REPO_NAME ($HOOK_ROLE): launching background rebuild (log: ${HOME}/.cache/graphify-workspace-rebuild.log)"
fi

# Hand over the FILTERED set. graphify-out/ holds this tool's own output —
# a graph.json of several hundred MB — and indexing it both wastes the
# rebuild and feeds the graph back into itself. _NON_GRAPH was already
# computed for the emptiness guard above but was not what got passed, so
# the loop guard this file describes was never actually in force.
graphify_launch_rebuild "$_NON_GRAPH" "$WORKSPACE"
# graphify-workspace-hook-end
