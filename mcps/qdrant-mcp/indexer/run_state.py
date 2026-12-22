"""Index state shared by index_repos.py and index_obsidian.py.

The state records which points each file has in Qdrant. An entry lost while its
points still exist orphans them: nothing else knows to delete them.
"""

import fcntl
from pathlib import Path


def lock_state(state_file: Path):
    """Wait for exclusive use of a state file, and return the open lock.

    A one-shot run and a watcher share this file from separate containers. Each
    saves the whole state as it read it, so overlapping runs would drop each
    other's entries. The kernel releases the lock when the process ends, however
    it ends.
    """
    handle = open(state_file.with_name(f"{state_file.name}.lock"), "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("Waiting for another indexer run on this corpus to finish", flush=True)
        fcntl.flock(handle, fcntl.LOCK_EX)
    return handle


def mark_stale(entries: dict) -> dict:
    """The entries with blank hashes: their files are embedded again, and the
    points they already have are still known and deleted first."""
    return {key: {**entry, "hash": ""} for key, entry in entries.items()}


def keep_failed(prev_state: dict, new_state: dict, seen: set) -> dict:
    """Stale entries for files that are still there but that this run failed to
    index, so the next run retries them."""
    return mark_stale({k: prev_state[k] for k in seen if k in prev_state and k not in new_state})
