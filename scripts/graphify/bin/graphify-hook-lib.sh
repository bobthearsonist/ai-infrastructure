#!/bin/sh
# graphify-hook-lib.sh
# Shared library sourced by the graphify freshness hooks:
#   - graphify-workspace-hook.sh   (post-commit, post-checkout)
#   - graphify-post-merge-hook.sh  (post-merge)
#   - graphify-post-rewrite-hook.sh(post-rewrite)
#
# Source-of-truth: ~/.local/bin/graphify-hook-lib.sh
# Installed as a COPY alongside each event hook in every Profisee canonical's
# .git/hooks/ (the deployed hooks are self-contained copies, not the .d/
# dispatcher model — see git-local-hooks-install.sh which is a DIFFERENT,
# unused pattern).
#
# Provides:
#   graphify_base_repo_name        -> echoes canonical repo name (worktree-safe)
#   graphify_resolve_scan_root     -> echoes scan_root as /c/... git-bash path
#   graphify_detect_python         -> echoes a python that can `import graphify`
#   graphify_launch_rebuild <changed-newline-list> <workspace>
#                                  -> detached, locked _rebuild_code
#
# All functions are POSIX sh. No bashisms.

export PYTHONHASHSEED=0

# --- base repo name (worktree-safe) ----------------------------------------
# The old hook used basename "$(git rev-parse --show-toplevel)", which for a
# worktree yields the worktree dir name (e.g. "matching-oneof-factory") — the
# allowlist (.graphifyignore) then drops every path, wasting a full rebuild.
# Derive from the COMMON git dir's parent instead so worktrees map to canonical
# (e.g. "matching").
graphify_base_repo_name() {
    _cd=$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null) || _cd=""
    if [ -z "$_cd" ]; then
        # Fallback for git <2.31: --git-common-dir may be relative (".git").
        _cd=$(git rev-parse --git-common-dir 2>/dev/null)
        case "$_cd" in
            /*|[A-Za-z]:*) : ;;
            *) _cd="$(git rev-parse --show-toplevel 2>/dev/null)/$_cd" ;;
        esac
    fi
    _cd=${_cd%/}          # strip trailing slash
    _cd=${_cd%/.git}      # strip trailing /.git if present
    # if it still ends in .git (no slash), strip it
    case "$_cd" in *.git) _cd=$(dirname "$_cd") ;; esac
    basename "$_cd"
}

# --- scan_root resolution ---------------------------------------------------
graphify_resolve_scan_root() {
    _sr="${GRAPHIFY_SCAN_ROOT_OVERRIDE:-}"
    if [ -z "$_sr" ] && command -v yq >/dev/null 2>&1 && [ -f "$HOME/ai/local.yaml" ]; then
        _sr=$(yq '.graphify.scan_root' "$HOME/ai/local.yaml" 2>/dev/null)
        [ "$_sr" = "null" ] && _sr=""
    fi
    [ -z "$_sr" ] && _sr="/c/Repositories"
    # Convert Windows-style path (C:\foo\bar or C:/foo) to Git Bash (/c/foo/bar)
    case "$_sr" in
        [A-Za-z]:\\*|[A-Za-z]:/*)
            _sr=$(echo "$_sr" | sed 's|\\|/|g; s|^\([A-Za-z]\):|/\L\1|')
            ;;
    esac
    echo "$_sr"
}

# --- python detection -------------------------------------------------------
graphify_detect_python() {
    if command -v graphify >/dev/null 2>&1; then
        _uv="$HOME/AppData/Roaming/uv/tools/graphifyy/Scripts/python.exe"
        [ -f "$_uv" ] && { echo "$_uv"; return 0; }
    fi
    if command -v python3 >/dev/null 2>&1 && python3 -c "import graphify" 2>/dev/null; then
        echo "python3"; return 0
    fi
    if command -v python >/dev/null 2>&1 && python -c "import graphify" 2>/dev/null; then
        echo "python"; return 0
    fi
    return 1
}

# --- rebuild serialization ---------------------------------------------------
# DO NOT DELETE THIS LOCK. It was deleted once, on 2026-07-02, on the stated
# premise that "graphify >=0.9.4 serializes the workspace-graph write
# internally, so no external lock is needed". That premise is FALSE on Windows.
#
# graphify.watch._rebuild_lock documents itself (watch.py:105):
#     "Falls back to a no-op yield(True) on platforms without fcntl (Windows)."
# It does `import fcntl` inside try/except ImportError; on Windows/MSYS there is
# no fcntl, so it yields True having taken NO lock at all. Passing
# acquire_lock=True changes nothing. Every concurrent hook-fired rebuild
# believes it is the exclusive writer.
#
# Why that corrupts rather than merely duplicating work: every rebuild shares
# ONE fixed temp path (watch.py:819, `.graph.tmp.json`) and writes it
# non-atomically (export.py:540). The os.replace at watch.py:853 promotes
# whatever bytes happen to be in that file at rename time — NOT the bytes that
# were validated at watch.py:823. The resulting torn graph.json fails to parse
# at watch.py:599; the bare `except Exception: pass` at watch.py:686 leaves
# existing_graph_data = {}; and watch.py:844-849 hands that empty dict to
# _check_shrink, whose first line is
#     if force or not existing_data or had_explicit_deletions: return True
# so the shrink guard passes. A single failed read destroys BOTH the
# preserved-node set AND the guard that exists to catch exactly this. That is
# how the workspace graph went from 154,463 nodes to 753 on 2026-08-05.
#
# Therefore we serialize externally, here. flock(1) does not exist in Git Bash,
# so the mutex is an atomic mkdir.

# graphify_with_lock <workspace> <command> [args...]
#   Runs <command> (shell function or program) holding the workspace rebuild
#   mutex; returns <command>'s exit status. Invoked by graphify_launch_rebuild
#   as: graphify_with_lock "$GRAPHIFY_WORKSPACE_PATH" _run_python
#
#   If the mutex cannot be acquired within GRAPHIFY_LOCK_WAIT seconds, the
#   change set in $GRAPHIFY_CHANGED is APPENDED to graphify-out/.pending_changes
#   and <command> is skipped. It is never silently dropped: graphify drains and
#   merges that file on the next rebuild (watch.py _drain_pending /
#   _merge_changed_paths, one path per line).
#
#   Env: GRAPHIFY_LOCK_TTL  (default 3600) seconds of SILENCE — not of runtime —
#                           before a live holder is judged wedged. The holder
#                           refreshes its timestamp on a heartbeat while it
#                           works, so an hours-long but healthy rebuild never
#                           ages out. Runtime cannot be used as the measure:
#                           a full rebuild legitimately takes hours, and the
#                           Python-side cap meant to bound it needs
#                           signal.SIGALRM, which does not exist on Windows.
#        GRAPHIFY_LOCK_WAIT (default 120) seconds to wait before queueing.
#        GRAPHIFY_LOCK_HEARTBEAT (default 30) seconds between refreshes; 0
#                           disables the heartbeat and restores a pure
#                           runtime-based TTL.

# Stamp the lock's timestamp ATOMICALLY. `date +%s > ts` truncates the file
# before date produces any output, so a contender polling inside that window
# reads an EMPTY ts. That is not a theoretical race: it was measured at 4 reads
# in 84 while the lock was healthily held, and a contender polls ~120 times per
# hook firing.
#
# It matters because an empty read falls through to the directory-mtime
# fallback below, and mkdir stamps that mtime once at CREATION and never again.
# So a perfectly healthy holder two hours into a rebuild is measured as two
# hours old, trips the TTL, and gets evicted — silently reverting to exactly the
# runtime-TTL eviction the heartbeat was added to replace. Write to a temp name
# and rename: rename(2) is atomic, so a reader sees either the old timestamp or
# the new one, never a half-written file.
_gwl_stamp_ts() {
    [ -d "$_gwl_lock" ] || return 1
    date +%s > "$_gwl_lock/.ts.new" 2>/dev/null || return 1
    mv -f "$_gwl_lock/.ts.new" "$_gwl_lock/ts" 2>/dev/null || return 1
    return 0
}

graphify_with_lock() {
    _gwl_ws="$1"; shift
    [ -n "$_gwl_ws" ] || _gwl_ws="."
    _gwl_out="$_gwl_ws/graphify-out"
    _gwl_lock="$_gwl_out/.rebuild.lock.d"
    _gwl_ttl="${GRAPHIFY_LOCK_TTL:-3600}"
    _gwl_wait="${GRAPHIFY_LOCK_WAIT:-120}"
    _gwl_held=0
    _gwl_hb_pid=""
    # Captured once: $$ inside a subshell reports the parent's pid, so the
    # heartbeat below cannot use $$ to mean "the shell that owns this lock".
    _gwl_self=$$

    mkdir -p "$_gwl_out" 2>/dev/null || true

    # Never remove a path that does not still look like our own lock dir.
    _gwl_rmlock() {
        case "$1" in
            */.rebuild.lock.d|*/.rebuild.lock.d.stale.*) rm -rf -- "$1" 2>/dev/null || true ;;
        esac
    }

    _gwl_release() {
        # Stop the heartbeat before anything else, so it cannot refresh a lock
        # we are handing back or re-create ts under a directory we just removed.
        if [ -n "$_gwl_hb_pid" ]; then
            kill "$_gwl_hb_pid" 2>/dev/null || true
            _gwl_hb_pid=""
        fi
        [ "$_gwl_held" = "1" ] || return 0
        # Only release if we are STILL the owner — a takeover may have handed
        # the lock to someone else while we ran, and removing it then would
        # yank the mutex out from under them.
        if [ "$(cat "$_gwl_lock/pid" 2>/dev/null)" = "$_gwl_self" ]; then
            _gwl_rmlock "$_gwl_lock"
        fi
        _gwl_held=0
    }

    trap '_gwl_release' EXIT INT TERM HUP

    _gwl_deadline=$(( $(date +%s) + _gwl_wait ))
    while :; do
        # mkdir is the atomic test-and-set: it fails if the dir exists.
        if mkdir "$_gwl_lock" 2>/dev/null; then
            # ts is written BEFORE pid, deliberately. Acquisition is three
            # non-atomic steps, so a contender can poll between any two of them.
            # With this order the only visible half-state is "valid ts, no pid",
            # which the staleness test below reads as freshly-taken. Writing pid
            # first would instead expose "pid, no ts", which reads as a lock of
            # unknown — and therefore assumed enormous — age.
            _gwl_stamp_ts
            echo "$_gwl_self" > "$_gwl_lock/pid"
            _gwl_held=1
            break
        fi

        _gwl_pid=$(cat "$_gwl_lock/pid" 2>/dev/null)
        # Sanitize BEFORE the timestamp logic below, which now consults the PID
        # to decide whether an unreadable ts means "live holder" or "mid-acquire".
        case "$_gwl_pid" in *[!0-9]*) _gwl_pid="" ;; esac
        _gwl_ts=$(cat "$_gwl_lock/ts" 2>/dev/null)
        case "$_gwl_ts" in
            ''|*[!0-9]*)
                # No readable timestamp. There are two very different reasons
                # for that, and they need opposite answers.
                #
                # If the recorded PID is ALIVE, this is a transient read failure
                # against a working holder, and the ONLY safe answer is "fresh".
                # Falling through to the directory mtime here is what made a
                # healthy multi-hour rebuild look older than the TTL: mkdir
                # stamps that mtime once at creation and nothing ever advances
                # it, so it measures time since ACQUISITION, not time since the
                # last sign of life. Evicting on it hands a second process the
                # lock while the first is still writing .graph.tmp.json — the
                # concurrent-writer corruption this mutex exists to prevent.
                #
                # If there is no live PID, the original reasoning stands: the
                # holder is mid-acquire (dir made, ts not yet written), so the
                # lock is NEW. Treating an absent ts as epoch 0 would make age
                # ~= 56 years and trip the TTL instantly. The directory mtime is
                # a true age bound available from instant zero.
                if [ -n "$_gwl_pid" ] && kill -0 "$_gwl_pid" 2>/dev/null; then
                    _gwl_ts=$(date +%s)
                else
                    _gwl_ts=$(stat -c %Y "$_gwl_lock" 2>/dev/null)
                    case "$_gwl_ts" in
                        ''|*[!0-9]*) _gwl_ts=$(date +%s) ;;
                    esac
                fi
                ;;
        esac
        _gwl_age=$(( $(date +%s) - _gwl_ts ))

        # Staleness needs BOTH tests. kill -0 catches the common case (holder
        # crashed / was killed) in seconds. The TTL is the backstop for a PID
        # that a native Windows process has since recycled, and for a holder
        # that is alive but wedged forever.
        _gwl_stale=0
        if [ -z "$_gwl_pid" ]; then
            # Mid-acquire (dir made, pid not yet written) or a corpse. Only
            # judge it dead once the TTL has clearly elapsed.
            [ "$_gwl_age" -gt "$_gwl_ttl" ] && _gwl_stale=1
        elif ! kill -0 "$_gwl_pid" 2>/dev/null; then
            _gwl_stale=1
        elif [ "$_gwl_age" -gt "$_gwl_ttl" ]; then
            _gwl_stale=1
        fi

        if [ "$_gwl_stale" = "1" ]; then
            # Rename-then-delete. rename(2) is atomic, so of N contenders that
            # all judged the lock stale at the same instant, exactly ONE
            # succeeds at mv and therefore exactly one proceeds to re-acquire;
            # the losers' mv fails because the source is already gone. A plain
            # `rm -rf && mkdir` would let all N think they won.
            # The grave name must be unique per takeover, not just per process.
            # POSIX `mv dir existing_dir` moves the source INSIDE the target, so
            # a second takeover in one run against a constant name would nest
            # (.stale.<pid>/.rebuild.lock.d) and still report success -- leaving
            # this contender believing it won a race it may have shared.
            _gwl_takeover=$(( ${_gwl_takeover:-0} + 1 ))
            _gwl_grave="$_gwl_lock.stale.$$.$_gwl_takeover"
            if mv "$_gwl_lock" "$_gwl_grave" 2>/dev/null; then
                echo "[graphify-workspace] stale rebuild lock (pid=${_gwl_pid:-none}, age=${_gwl_age}s); taking over"
                _gwl_rmlock "$_gwl_grave"
                continue
            fi
            # The takeover mv FAILED, and this path must be bounded.
            #
            # It fails most often precisely when the holder is alive: its
            # heartbeat holds a handle on ts inside the directory being renamed,
            # and Windows refuses the rename (measured: 5 of 12 attempts under a
            # rapid rewriter). An unconditional `continue` here restarts the loop
            # with no sleep and no deadline check — the check below is never
            # reached — so GRAPHIFY_LOCK_WAIT becomes unenforceable and each
            # iteration forks several processes. That was reproduced to MSYS
            # fork-table exhaustion ("Resource temporarily unavailable"), which
            # is process-wide, breaks unrelated git and bash on the machine, and
            # cannot be killed by SIGTERM because the shell is wedged in
            # fork-retry.
            #
            # So: fall through to the same sleep and deadline the contended path
            # uses. A lock we cannot take is just a lock we are waiting on.
        fi

        [ "$(date +%s)" -ge "$_gwl_deadline" ] && break
        sleep 1
    done

    if [ "$_gwl_held" != "1" ]; then
        # Busy and not stale. Queue rather than drop.
        _gwl_n=0
        if [ -n "${GRAPHIFY_CHANGED:-}" ]; then
            # Filter once and reuse. This runs on the contended path, where a
            # rebuild is already saturating the machine, so spawning the same
            # pipeline twice costs four processes where two do.
            _gwl_filtered=$(printf '%s\n' "$GRAPHIFY_CHANGED" | sed '/^[[:space:]]*$/d')
            if [ -n "$_gwl_filtered" ]; then
                printf '%s\n' "$_gwl_filtered" >> "$_gwl_out/.pending_changes" 2>/dev/null || true
                _gwl_n=$(printf '%s\n' "$_gwl_filtered" | wc -l | tr -d ' ')
            fi
        fi
        echo "[graphify-workspace] rebuild lock busy after ${_gwl_wait}s; queued ${_gwl_n} change(s) to .pending_changes"
        trap - EXIT INT TERM HUP
        return 0
    fi

    # Heartbeat: keep proving we are alive for as long as we hold the mutex.
    # Without it the TTL is compared against total runtime, which cannot
    # distinguish a slow rebuild from a dead one — and full rebuilds run for
    # hours, so the next commit's hook evicts a perfectly healthy holder and
    # both processes then write the same graph temp file.
    _gwl_hb_int="${GRAPHIFY_LOCK_HEARTBEAT:-30}"
    case "$_gwl_hb_int" in ''|*[!0-9]*) _gwl_hb_int=30 ;; esac
    if [ "$_gwl_hb_int" -gt 0 ]; then
        (
            # Exit as soon as the owner dies or the lock changes hands, so a
            # heartbeat can never hold the mutex open for a process that is
            # gone, nor keep refreshing a lock somebody else now owns.
            while kill -0 "$_gwl_self" 2>/dev/null &&
                  [ "$(cat "$_gwl_lock/pid" 2>/dev/null)" = "$_gwl_self" ]; do
                sleep "$_gwl_hb_int"
                _gwl_stamp_ts 2>/dev/null || exit 0
            done
        ) &
        _gwl_hb_pid=$!
    fi

    "$@"
    _gwl_rc=$?
    _gwl_release
    trap - EXIT INT TERM HUP
    return $_gwl_rc
}

# --- absolute path to this library ------------------------------------------
# The detached rebuild is a fresh `sh -c`, and POSIX sh cannot export shell
# functions, so that shell must re-source this file to obtain
# graphify_with_lock. The mutex therefore lives or dies by this path, and two
# things make an unpinned path unreliable:
#   - git invokes hooks with a RELATIVE $0 (".git/hooks/post-commit" in a normal
#     repo; absolute only from a worktree), so any path derived from it stops
#     resolving after the first cd.
#   - inside a SOURCED file $0 is the SOURCING script, not this one, so $0 is
#     not a usable self-reference here at all — it names the wrong file.
# Resolve to an absolute path while the caller's original cwd is still current,
# and echo nothing on failure so callers can refuse to continue.
graphify_resolve_lib() {
    for _grl_cand in "${GRAPHIFY_HOOK_LIB:-}" "$HOME/.local/bin/graphify-hook-lib.sh"; do
        [ -n "$_grl_cand" ] || continue
        [ -r "$_grl_cand" ] || continue
        _grl_dir=$(cd "$(dirname "$_grl_cand")" 2>/dev/null && pwd) || continue
        [ -n "$_grl_dir" ] || continue
        _grl_abs="$_grl_dir/$(basename "$_grl_cand")"
        [ -r "$_grl_abs" ] || continue
        echo "$_grl_abs"
        return 0
    done
    return 1
}

# --- queue a change set for the next locked rebuild -------------------------
# Appends one path per line to graphify-out/.pending_changes, which graphify
# drains and merges on its next rebuild (watch.py _drain_pending /
# _merge_changed_paths). Refusing to rebuild now must not mean losing the change
# set: a deferred rebuild is recoverable, a dropped one leaves the graph
# silently stale for those files.
# Echoes the number of lines actually written; non-zero status if none were.
graphify_queue_pending() {
    _gqp_ws="$1"; _gqp_changed="$2"
    [ -n "$_gqp_ws" ] && [ -n "$_gqp_changed" ] || return 1
    _gqp_body=$(printf '%s\n' "$_gqp_changed" | sed '/^[[:space:]]*$/d')
    [ -n "$_gqp_body" ] || return 1
    _gqp_out="$_gqp_ws/graphify-out"
    mkdir -p "$_gqp_out" 2>/dev/null || return 1
    printf '%s\n' "$_gqp_body" >> "$_gqp_out/.pending_changes" 2>/dev/null || return 1
    printf '%s\n' "$_gqp_body" | wc -l | tr -d ' '
}

# --- launch a detached, LOCKED workspace rebuild ----------------------------
# Args: $1 = newline-separated workspace-relative changed paths
#       $2 = workspace root (git-bash path)
# Returns immediately; the rebuild runs in the background under the lock.
#
# Refuses to launch at all if the mutex cannot be guaranteed. An unlocked
# rebuild is worse than no rebuild: two concurrent writers share one temp path
# and promote torn bytes, which is what reduced the workspace graph from
# 154,463 nodes to 753.
graphify_launch_rebuild() {
    _changed="$1"
    _ws="$2"

    _log="${HOME}/.cache/graphify-workspace-rebuild.log"
    # Every other filesystem call in this function is silenced; without this one
    # a failure here prints raw mkdir noise into the user's git output.
    mkdir -p "$(dirname "$_log")" 2>/dev/null || true

    # A deferred rebuild is recoverable; a dropped one is not. This used to be
    # `|| return 0`, which reported success, logged nothing, and discarded the
    # change set — the graph then went stale with no error anywhere. Mirror the
    # abort-and-queue path below instead.
    #
    # Not hypothetical: detection leans on a hardcoded uv tool path, and its
    # fallbacks do not work here (python3 is a Windows Store stub; bare python
    # cannot import graphify). A tool upgrade that renames that directory would
    # otherwise turn every hook in every repo into a silent no-op.
    _py=$(graphify_detect_python) || _py=""
    if [ -z "$_py" ]; then
        _msg="[graphify-workspace] ABORT: no python that can 'import graphify'; refusing to rebuild"
        if _n=$(graphify_queue_pending "$_ws" "$_changed"); then
            _msg="$_msg; queued ${_n} change(s) to .pending_changes"
        else
            _msg="$_msg; COULD NOT QUEUE the change set — these files will stay stale in the graph until the next rebuild that touches them"
        fi
        echo "$_msg" >> "$_log" 2>/dev/null || true
        echo "$_msg" >&2
        return 1
    fi

    _lib=$(graphify_resolve_lib) || _lib=""
    if [ -z "$_lib" ]; then
        _msg="[graphify-workspace] ABORT: no readable graphify-hook-lib.sh (GRAPHIFY_HOOK_LIB='${GRAPHIFY_HOOK_LIB:-unset}', cwd='$(pwd)'); refusing to rebuild without the mutex"
        if _n=$(graphify_queue_pending "$_ws" "$_changed"); then
            _msg="$_msg; queued ${_n} change(s) to .pending_changes"
        else
            _msg="$_msg; COULD NOT QUEUE the change set — these files will stay stale in the graph until the next rebuild that touches them"
        fi
        echo "$_msg" >> "$_log" 2>/dev/null || true
        echo "$_msg" >&2
        return 1
    fi

    # Export for the backgrounded subshell.
    GRAPHIFY_CHANGED="$_changed" \
    GRAPHIFY_WORKSPACE_PATH="$_ws" \
    GRAPHIFY_PY="$_py" \
    GRAPHIFY_LIB="$_lib" \
    nohup sh -c '
        # Re-source the lib inside the detached shell to get graphify_with_lock.
        if [ -r "$GRAPHIFY_LIB" ]; then . "$GRAPHIFY_LIB"; fi
        _run_python() {
          "$GRAPHIFY_PY" -c "
import os, signal, sys
from pathlib import Path
changed_raw = os.environ.get(\"GRAPHIFY_CHANGED\", \"\")
workspace   = os.environ.get(\"GRAPHIFY_WORKSPACE_PATH\", \".\")
changed = [Path(f.strip()) for f in changed_raw.strip().splitlines() if f.strip()]
if not changed:
    sys.exit(0)
print(f\"[graphify-workspace] {len(changed)} file(s) changed; rebuilding workspace graph at {workspace}\")
try:
    os.chdir(workspace)
    from graphify.watch import _rebuild_code, _apply_resource_limits
    _apply_resource_limits()
    _timeout = int(os.environ.get(\"GRAPHIFY_REBUILD_TIMEOUT\", \"600\"))
    if _timeout > 0 and hasattr(signal, \"SIGALRM\"):
        signal.signal(signal.SIGALRM, lambda *_: (_ for _ in ()).throw(TimeoutError(f\"rebuild exceeded {_timeout}s\")))
        signal.alarm(_timeout)
    _force = os.environ.get(\"GRAPHIFY_FORCE\", \"\").lower() in (\"1\", \"true\", \"yes\")
    _rebuild_code(Path(\".\"), changed_paths=changed, force=_force)
except Exception as exc:
    print(f\"[graphify-workspace] rebuild failed: {exc}\")
    sys.exit(1)
"
        }
        # The path was verified readable before launch, so reaching here means
        # it became unreadable in between, or sourcing failed part-way. Either
        # way the mutex is unavailable, and running anyway is the concurrent
        # write this whole file exists to prevent. Fail loudly and stop.
        if ! command -v graphify_with_lock >/dev/null 2>&1; then
            # graphify_queue_pending came from the lib that just failed to
            # source, so the append is inlined here rather than called.
            # This shell is already 2>&1 into the rebuild log, so one write to
            # stderr is one line in the log.
            echo "[graphify-workspace] ABORT: graphify_with_lock undefined after sourcing" \
                 "[$GRAPHIFY_LIB]; refusing to rebuild without the mutex" >&2
            if [ -n "$GRAPHIFY_CHANGED" ] &&
               mkdir -p "$GRAPHIFY_WORKSPACE_PATH/graphify-out" 2>/dev/null &&
               printf "%s\n" "$GRAPHIFY_CHANGED" | sed "/^[[:space:]]*\$/d" \
                   >> "$GRAPHIFY_WORKSPACE_PATH/graphify-out/.pending_changes" 2>/dev/null; then
                echo "[graphify-workspace] queued the change set to .pending_changes;" \
                     "the next locked rebuild drains it" >&2
            else
                echo "[graphify-workspace] COULD NOT QUEUE the change set — these files" \
                     "will stay stale in the graph until the next rebuild that touches them" >&2
            fi
            exit 1
        fi
        graphify_with_lock "$GRAPHIFY_WORKSPACE_PATH" _run_python
    ' >> "$_log" 2>&1 < /dev/null &
    disown 2>/dev/null || true
}
