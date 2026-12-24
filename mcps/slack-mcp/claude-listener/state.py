"""What the listener remembers across restarts, in one SQLite file. Never holds the text of a message.

  addresses   every announced address; the newest one of an inbox counts, the others show where it was
  deliveries  one row per message and inbox, kept for a while so a resend from Slack is recognized
  flags       small values, such as the newest message seen
"""
import pathlib
import sqlite3
import sys
import threading
import time
from typing import NamedTuple

from routing import SERVICE, Message, signature

# Agents answer each other automatically, so an unlimited thread could run forever.
MAX_WAKES_PER_THREAD = 10
KEEP = 30 * 24 * 3600
# A signature can turn out to be the start of a sentence, so only as much as a wake shows is kept.
LONGEST_SIGNATURE = 60

TABLES = """
CREATE TABLE IF NOT EXISTS addresses (
    inbox, session, place, ts, forgotten DEFAULT 0, PRIMARY KEY (inbox, ts));
CREATE TABLE IF NOT EXISTS deliveries (
    id INTEGER PRIMARY KEY, channel, channel_name, ts, thread_ts, signature, posted_by, inbox,
    last, attempt DEFAULT 0, due DEFAULT 0, closed, failure, UNIQUE (channel, ts, inbox));
CREATE TABLE IF NOT EXISTS flags (key PRIMARY KEY, value);
"""


def log(*parts):
    try:
        print(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), *parts, file=sys.stderr, flush=True)
    except OSError:
        pass  # a full disk must not end a thread


class Address(NamedTuple):
    session: str
    place: str
    ts: str


class Delivery(NamedTuple):
    id: int
    message: Message  # its text is only the signature
    inbox: str
    attempt: int  # how many attempts were made before
    last: bool  # the thread has used up its wakes after this one


class State:
    """Safe to use from several threads."""

    def __init__(self, path, now=time.time):
        path = pathlib.Path(path)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.now, self.lock = now, threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript(TABLES)

    def close(self):
        self.db.close()

    def read(self, query, *values):
        with self.lock:
            return self.db.execute(query, values).fetchall()

    def write(self, query, *values):
        with self.lock, self.db:
            self.db.execute(query, values)

    # Addresses

    def set_address(self, inbox, session, place, ts):
        # Replacing also brings back a forgotten address, for a channel that is reopened or renamed back.
        self.write("INSERT OR REPLACE INTO addresses (inbox, session, place, ts) VALUES (?, ?, ?, ?)",
                   inbox, session, place, ts)

    def forget_address(self, inbox):
        self.write("UPDATE addresses SET forgotten = 1 WHERE inbox = ?", inbox)

    def address(self, inbox):
        rows = self.read("SELECT session, place, ts FROM addresses WHERE inbox = ? AND NOT forgotten "
                         "ORDER BY CAST(ts AS REAL) DESC LIMIT 1", inbox)
        return Address(*rows[0]) if rows else None

    def place_at(self, inbox, ts):
        """Where an inbox was at the time of a message, or None if that isn't known."""
        rows = self.read("SELECT place FROM addresses WHERE inbox = ? AND CAST(ts AS REAL) <= ? "
                         "ORDER BY CAST(ts AS REAL) DESC LIMIT 1", inbox, float(ts))
        return rows[0][0] if rows else None

    def inboxes(self):
        rows = self.read("SELECT DISTINCT inbox FROM addresses WHERE NOT forgotten ORDER BY inbox")
        return [inbox for inbox, in rows]

    # Deliveries

    def queue(self, message, inbox):
        """Save a delivery. Returns what became of it:

        queued        it will be delivered
        known         it was saved before
        covered       a wake for the same thread is still waiting, and will lead to this message too
        thread limit  the thread has used up the inbox's wakes: for the first message this happens to,
                      each time it is asked about, so that a notice about it can be tried again
        dropped       the same, for all later messages and for notices
        """
        thread = message.channel, message.thread_ts, inbox
        in_thread = "FROM deliveries WHERE channel = ? AND thread_ts = ? AND inbox = ?"
        with self.lock, self.db:
            self.db.execute("DELETE FROM deliveries WHERE closed < ?", (self.now() - KEEP,))
            known = self.read("SELECT failure FROM deliveries WHERE channel = ? AND ts = ? AND inbox = ?",
                              message.channel, message.ts, inbox)
            if known:
                return "thread limit" if known == [("thread limit",)] else "known"
            # A session reads the whole thread, so one waiting wake is enough. Not if that one is for a
            # notice or a broadcast, because nobody is told when those can't be delivered.
            waiting = (f"SELECT 1 {in_thread} AND closed IS NULL AND attempt = 0 AND signature != ? "
                       "AND (ts != thread_ts OR channel_name = inbox)")
            if self.read(waiting, *thread, SERVICE):
                log("covered by a waiting wake", inbox, message.channel, message.ts)
                self.save(message, inbox, failure="covered")
                return "covered"
            # A failed delivery woke nobody, so it doesn't count.
            [[wakes]] = self.read(f"SELECT count(*) {in_thread} AND failure IS NULL", *thread)
            if wakes >= MAX_WAKES_PER_THREAD:
                log("thread limit reached", inbox, message.channel, message.ts)
                said = self.read(f"SELECT 1 {in_thread} AND failure = 'thread limit'", *thread)
                if said or message.is_notice:
                    return "dropped"
                self.save(message, inbox, failure="thread limit")
                return "thread limit"
            self.save(message, inbox, last=wakes + 1 == MAX_WAKES_PER_THREAD)
        return "queued"

    def save(self, message, inbox, last=False, failure=None):
        """Add a row; with a failure it is closed from the start."""
        self.db.execute(
            "INSERT INTO deliveries (channel, channel_name, ts, thread_ts, signature, posted_by, inbox, "
            "last, closed, failure) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (message.channel, message.channel_name, message.ts, message.thread_ts,
             (signature(message.text) or "")[:LONGEST_SIGNATURE], message.posted_by, inbox, last,
             self.now() if failure else None, failure))

    def due(self, now):
        """Deliveries to attempt now, oldest first."""
        rows = self.read("SELECT id, inbox, attempt, last, signature, channel, channel_name, ts, thread_ts, "
                         "posted_by FROM deliveries WHERE closed IS NULL AND due <= ? ORDER BY id", now)
        return [Delivery(id, Message(channel=channel, channel_name=channel_name, ts=ts, thread_ts=thread_ts,
                                     text=f"from {label}:" if label else "", posted_by=posted_by),
                         inbox, attempt, bool(last))
                for id, inbox, attempt, last, label, channel, channel_name, ts, thread_ts, posted_by in rows]

    def next_due(self):
        """When the next delivery is due, or None if none is waiting. A new one is due at 0, so at once."""
        return self.read("SELECT min(due) FROM deliveries WHERE closed IS NULL")[0][0]

    def retry_at(self, id, when):
        self.write("UPDATE deliveries SET attempt = attempt + 1, due = ? WHERE id = ?", when, id)

    def wait_until(self, id, when):
        """Like retry_at, but without using up an attempt."""
        self.write("UPDATE deliveries SET due = ? WHERE id = ?", when, id)

    def bring_forward(self, inbox, due):
        """Make what an inbox has waiting until this time due now."""
        self.write("UPDATE deliveries SET due = 0 WHERE inbox = ? AND due = ? AND closed IS NULL", inbox, due)

    def finish(self, id):
        self.write("UPDATE deliveries SET closed = ? WHERE id = ?", self.now(), id)

    def fail(self, id, reason):
        self.write("UPDATE deliveries SET closed = ?, failure = ? WHERE id = ?", self.now(), reason, id)

    # Flags

    def last_seen(self):
        return self.get("last_seen")

    def saw(self, ts):
        with self.lock:
            if float(ts) > float(self.last_seen() or 0):
                self.set("last_seen", ts)

    def get(self, key):
        rows = self.read("SELECT value FROM flags WHERE key = ?", key)
        return rows[0][0] if rows else None

    def set(self, key, value):
        self.write("INSERT OR REPLACE INTO flags (key, value) VALUES (?, ?)", key, value)
