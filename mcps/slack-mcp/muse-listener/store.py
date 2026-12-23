"""Files shared by the listener and the hook. Standard library only, so the hook needs no setup.

  new/      saved by the listener, not given to Muse yet
  started/  given to Muse; comes back after RETRY_AFTER unless Muse marks it done
  done/     finished, kept for a while so a resend from Slack is recognized
  failed/   given to Muse MAX_ATTEMPTS times and never finished
  threads/  one file per thread Muse takes part in, holding the messages that woke it
  alive     touched by the listener while Slack's connection works
  asked     written by the hook when it asks Muse to restart the listener
"""
import json
import os
import pathlib
import time

RETRY_AFTER = 10 * 60
MAX_ATTEMPTS = 3
# Agents answer each other automatically, so an unlimited thread could run forever.
MAX_WAKES_PER_THREAD = 10
# Slack pings every few seconds, so two silent minutes mean the listener is gone.
ALIVE_FOR = 120
KEEP = 30 * 24 * 3600


def write(path, value):
    partial = path.with_name(f".{path.name}")
    with open(partial, "w", encoding="utf-8") as file:
        json.dump(value, file)
        file.flush()
        os.fsync(file.fileno())
    partial.rename(path)


def files(folder):
    return sorted(folder.glob("[!.]*"), key=lambda path: path.stat().st_mtime_ns)


class Store:
    def __init__(self, root):
        self.root = pathlib.Path(root)
        for name in ("new", "started", "done", "failed", "threads"):
            folder = self.root / name
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            setattr(self, name, folder)
        self.alive, self.asked = self.root / "alive", self.root / "asked"

    # Messages

    def add(self, name, item):
        """Save a message; False if it was seen before."""
        if any((folder / name).exists() for folder in (self.new, self.started, self.done, self.failed)):
            return False
        write(self.new / name, {"id": name, **item, "attempt": 0})
        return True

    def due(self, now, dry_run=False):
        """Messages to give to Muse now, oldest first."""
        items = []
        overdue = [path for path in files(self.started) if now - path.stat().st_mtime >= RETRY_AFTER]
        for path in overdue + files(self.new):
            item = json.loads(path.read_text(encoding="utf-8"))
            item["attempt"] += 1
            target = self.started if item["attempt"] <= MAX_ATTEMPTS else self.failed
            if not dry_run:
                write(target / path.name, item)
                if path.parent != target:
                    path.unlink()
            if target is self.started:
                items.append(item)
        return items

    def finish(self, name):
        path = self.started / pathlib.Path(name).name
        if not path.is_file():
            return False
        path.rename(self.done / path.name)
        return True

    # Threads

    def joined(self, thread):
        return (self.threads / thread).exists()

    def join(self, thread):
        (self.threads / thread).touch()

    def wakes(self, thread):
        path = self.threads / thread
        return len(path.read_text(encoding="utf-8").split()) if path.exists() else 0

    def count_wake(self, thread, ts):
        with open(self.threads / thread, "a", encoding="utf-8") as file:
            file.write(ts + "\n")

    def prune(self, now):
        for folder in (self.done, self.failed, self.threads):
            for path in files(folder):
                if now - path.stat().st_mtime > KEEP:
                    path.unlink()

    # Listener health

    def silent_for(self, now):
        """Seconds since the listener was last connected, or None if it never was."""
        return now - self.alive.stat().st_mtime if self.alive.exists() else None

    def restart_attempt(self, now, dry_run=False):
        """1, 2, 3... when Muse should restart the listener now, otherwise 0.

        The wait doubles each time, so a listener that can't start doesn't keep using tokens.
        """
        silent = self.silent_for(now)
        if silent is not None and silent < ALIVE_FOR:
            if not dry_run:
                self.asked.unlink(missing_ok=True)
            return 0
        asked = json.loads(self.asked.read_text(encoding="utf-8")) if self.asked.exists() else {"attempt": 0, "at": 0}
        if asked["attempt"] and now - asked["at"] < RETRY_AFTER * 2 ** (asked["attempt"] - 1):
            return 0
        attempt = asked["attempt"] + 1
        if not dry_run:
            write(self.asked, {"attempt": attempt, "at": now})
        return attempt


def check(store, now, dry_run=False):
    """What Muse should be woken for, or None."""
    result = {}
    messages = store.due(now, dry_run)
    if messages:
        result["messages"] = messages
    attempt = store.restart_attempt(now, dry_run)
    if attempt:
        result["restart_listener"] = {"attempt": attempt}
    return result or None


def main():
    root = pathlib.Path(__file__).resolve().parent / "state"
    result = check(Store(root), time.time(), bool(os.environ.get("HATCH_HOOK_DRY_RUN")))
    if result:
        print(json.dumps(result))


if __name__ == "__main__":
    main()
