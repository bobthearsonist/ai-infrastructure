"""Files shared by the listener and the hook. Standard library only, so the hook needs no setup.

  new/      saved by the listener, not given to Muse yet
  started/  given to Muse; comes back after RETRY_AFTER unless Muse marks it done
  done/     finished, kept for a while so a resend from Slack is recognized
  failed/   given to Muse MAX_ATTEMPTS times and never finished
  threads/  one file per thread Muse takes part in, holding the messages that woke it
  alive     touched by the listener while Slack's connection works
  launches  how often the hook started the listener since it last stayed connected
  lock      locked by the listener while it runs
"""
import fcntl
import json
import os
import pathlib
import subprocess
import time

RETRY_AFTER = 10 * 60
MAX_ATTEMPTS = 3
# Agents answer each other automatically, so an unlimited thread could run forever.
MAX_WAKES_PER_THREAD = 10
# A listener that stops sooner than this counts as a failed launch.
STEADY_AFTER = 60
LONGEST_WAIT = 5 * 60
TELL_MUSE_AFTER = 4
LARGEST_LOG = 100_000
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
        self.alive, self.launches = self.root / "alive", self.root / "launches"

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
            # Handed over once more when it fails, so that Muse can say so instead of staying silent.
            item["gave_up"] = item["attempt"] > MAX_ATTEMPTS
            target = self.failed if item["gave_up"] else self.started
            if not dry_run:
                write(target / path.name, item)
                if path.parent != target:
                    path.unlink()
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

    # Listener

    def lock(self):
        """An open file that holds the lock until this process ends, or None if a listener has it."""
        lock = open(self.root / "lock", "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            return None
        return lock

    def silent_for(self, now):
        """Seconds since the listener was last connected, or None if it never was."""
        return now - self.alive.stat().st_mtime if self.alive.exists() else None

    def launch_due(self, now):
        """0 if no launch is due, otherwise the number of launches since the listener last stayed connected."""
        lock = self.lock()
        if not lock:
            return 0
        lock.close()
        last = {"count": 0, "at": 0}
        if self.launches.exists():
            last = json.loads(self.launches.read_text(encoding="utf-8"))
        if self.alive.exists() and self.alive.stat().st_mtime - last["at"] > STEADY_AFTER:
            last["count"] = 0
        if last["count"] and now - last["at"] < min(5 * 2 ** last["count"], LONGEST_WAIT):
            return 0
        write(self.launches, {"count": last["count"] + 1, "at": now})
        return last["count"] + 1


def launch(home):
    """Start the listener so that it outlives this process."""
    log = home / "listener.log"
    keep = log.exists() and log.stat().st_size < LARGEST_LOG
    with open(log, "a" if keep else "w", encoding="utf-8") as output:
        try:
            subprocess.Popen([home / ".venv/bin/python", home / "listener.py", "listen"], cwd=home,
                             stdin=subprocess.DEVNULL, stdout=output, stderr=output, start_new_session=True)
        except OSError as error:
            print(error, file=output)


def check(store, now, launch, dry_run=False):
    """Keep the listener running, and return what Muse should be woken for, or None."""
    result = {}
    launches = 0 if dry_run else store.launch_due(now)
    if launches:
        launch()
        # Every wake uses tokens, so only at 4, 8, 16... launches.
        if launches >= TELL_MUSE_AFTER and launches & (launches - 1) == 0:
            result["listener_down"] = {"launches": launches}
    messages = store.due(now, dry_run)
    if messages:
        result["messages"] = messages
    return result or None


def main():
    home = pathlib.Path(__file__).resolve().parent
    # Muse sets this to "0" on live runs.
    dry_run = os.environ.get("HATCH_HOOK_DRY_RUN") == "1"
    result = check(Store(home / "state"), time.time(), lambda: launch(home), dry_run)
    if result:
        print(json.dumps(result))


if __name__ == "__main__":
    main()
