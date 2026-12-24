"""Receive Slack messages over Socket Mode and wake the Claude sessions they are for.

Runs until stopped, using outbound connections only. The receiving thread saves which messages arrived
and acknowledges them. The second thread does everything that can take long: it reads the messages from
Slack, catches up after a gap, joins channels and runs `claude`.
"""
import fcntl
import itertools
import json
import os
import pathlib
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from delivery import Worker
from routing import SERVICE, Message, announcement, inbox_of, recipients, signature
from state import LONGEST_SIGNATURE, State, log

# Everything else with a subtype is an edit, delete, join or other housekeeping event.
MESSAGE_SUBTYPES = {None, "bot_message", "file_share", "thread_broadcast"}
CHANNEL_EVENTS = {"channel_created", "channel_archive", "channel_rename"}
CHANNEL, TS = re.compile(r"[A-Z0-9]+"), re.compile(r"\d+\.\d+")
SESSION = re.compile(r"session_[A-Za-z0-9]{1,64}")
GONE = {"channel_not_found", "is_archived", "not_in_channel", "thread_not_found"}
# About the app and not about one channel or thread, so everything waits until a person has repaired it.
REFUSED = {"account_inactive", "invalid_auth", "missing_scope", "not_authed", "token_expired",
           "token_revoked"}

MINUTE, HOUR, DAY = 60, 3600, 24 * 3600
# Catching up starts a little early, because messages can arrive out of order.
OVERLAP = 10 * MINUTE
# How old the first message of a thread can be for a catch-up to find new replies in it.
LOOK_BACK = 30 * DAY
LONGEST_PAUSE = MINUTE
# The second thread retries at least this often, unless the computer sleeps or is offline.
OFTEN = 10 * MINUTE
# A day, for each channel. Senders choose their own signature, so a limit for each isn't enough.
MAX_MISSING_ADDRESS_NOTICES = 10
PAGE = 200
ATTEMPTS = 5
# Enough of an earlier message to find its signature, so that a long thread fits in memory.
SIGNED = 250


class SlackError(Exception):
    """Slack answered with an error code, which is this exception's text."""


class RateLimited(ConnectionError):
    """Slack kept asking to wait. That is about a method, so other channels and threads fail as well."""


def reason(error):
    """Safe to log: the text of other errors can contain the socket's URL, which holds a ticket."""
    return f"{type(error).__name__} {error}" if isinstance(error, SlackError) else type(error).__name__


class Slack:
    def __init__(self, token, sleep=time.sleep):
        self.token, self.sleep = token, sleep

    def call(self, method, **arguments):
        request = urllib.request.Request(
            f"https://slack.com/api/{method}", data=urllib.parse.urlencode(arguments).encode(),
            headers={"Authorization": f"Bearer {self.token}"})
        for _ in range(ATTEMPTS):
            try:
                with urllib.request.urlopen(request, timeout=20) as response:
                    reply = json.loads(response.read())
            except urllib.error.HTTPError as error:
                if error.code != 429:
                    raise
                wait = int(error.headers.get("Retry-After") or MINUTE)
                log("rate limited", method, wait)
                self.sleep(wait)
            else:
                if not reply.get("ok"):
                    raise SlackError(reply.get("error"))
                return reply
        raise RateLimited

    def pages(self, method, key, **arguments):
        """The items of every page. Slack can return short pages, so only the cursor marks the end."""
        while True:
            reply = self.call(method, limit=PAGE, **arguments)
            yield from reply[key]
            arguments["cursor"] = (reply.get("response_metadata") or {}).get("next_cursor")
            if not arguments["cursor"]:
                return

    def thread(self, channel, ts, **arguments):
        """The messages of a thread, oldest first; just the one for a message without replies."""
        try:
            yield from self.pages("conversations.replies", "messages", channel=channel, ts=ts, **arguments)
        except SlackError as error:
            if str(error) not in GONE:
                raise


def is_message(item):
    return item.get("subtype") in MESSAGE_SUBTYPES and bool(TS.fullmatch(item.get("ts") or ""))


def to_message(channel, name, item):
    # Not `username`, which the sender can choose for each message.
    posted_by = (item.get("bot_profile") or {}).get("name") or item.get("user") or item.get("bot_id") or ""
    return Message(channel, name, item["ts"], item.get("thread_ts") or item["ts"], item.get("text") or "",
                   posted_by)


def address_helpers(config):
    helpers = config.get("address_helpers", {})
    for inbox, session in helpers.items():
        if not SESSION.fullmatch(session):
            raise ValueError(f"address_helpers: the value for {inbox} is not a session ID")
    return helpers


class Listener:
    """`handle` and what it calls run in the receiving thread, `work` and what it calls in the second one."""

    def __init__(self, config, state, slack, folder, worker=Worker, now=time.time, sleep=time.sleep):
        self.config, self.state, self.slack, self.now, self.sleep = config, state, slack, now, sleep
        self.place = config["place"].lower()
        self.places = [place.lower() for place in config.get("places", ())]
        self.worker = worker(state, self.place, self.notify, self.owner_notice, address_helpers(config))
        self.alive, self.last_frame = pathlib.Path(folder) / "alive", 0
        self.missed = False  # an event couldn't be saved
        self.switched_off = False  # Socket Mode, in the settings of the Slack app
        self.lock = threading.Lock()  # for the flags "waiting" and "catch_up_from"
        self.wake, self.gap, self.channels_changed = threading.Event(), threading.Event(), threading.Event()
        self.names = json.loads(state.get("channels") or "{}")  # channel ID -> name
        self.to_read = {}  # channel ID -> read its messages since
        self.reading = False  # to_read was filled after a gap, and isn't finished
        self.unjoined = {}  # channel ID -> [how often joining it failed, when to try again]
        self.unreadable = {}  # channel ID -> [when reading it first failed, and last]
        self.unroutable = {}  # thread -> [when routing it first failed, and last]
        self.refused = set()  # steps that failed because Slack refuses the app

    # Receiving

    def listen(self, connect):
        """Hold one connection after another. Slack closes each of them every few hours."""
        pause = 1
        while True:
            started, self.switched_off = self.now(), False
            try:
                self.hold(connect())
                log("closed by Slack")
            except Exception as error:
                log("connection lost", reason(error))
            if self.switched_off:
                pause = LONGEST_PAUSE
            else:
                steady = self.last_frame - started > MINUTE
                pause = 1 if steady else min(pause * 2, LONGEST_PAUSE)
            self.sleep(pause)

    def hold(self, socket):
        """Handle what arrives until the connection ends."""
        from websocket import ABNF

        def acknowledge(envelope_id):
            socket.send(json.dumps({"envelope_id": envelope_id}))

        try:
            while True:
                opcode, frame = socket.recv_data_frame(control_frame=True)
                if opcode == ABNF.OPCODE_CLOSE:
                    return
                if opcode == ABNF.OPCODE_TEXT and not self.handle(json.loads(frame.data), acknowledge):
                    return
                self.last_frame = self.now()
                if not self.refused and not self.missed:
                    self.alive.touch()  # the container's health check looks at its age
        finally:
            socket.close()

    def handle(self, envelope, acknowledge):
        """Process one envelope; returns False when Slack is about to close the connection."""
        kind = envelope.get("type")
        if kind == "disconnect":
            self.switched_off = envelope.get("reason") == "link_disabled"
            if self.switched_off:
                log("Socket Mode is switched off in the settings of the Slack app")
            return False
        if kind == "hello":
            log("connected")
            # However short the gap was: Slack doesn't promise to resend what it couldn't deliver.
            self.mark_gap()
            self.missed = False
            return True
        try:
            if self.missed:
                # Before a newer message moves last_seen past the one that couldn't be saved.
                self.mark_gap()
                self.missed = False
            if kind == "events_api":
                self.receive((envelope.get("payload") or {}).get("event") or {})
        except Exception as error:
            # Not acknowledged, so Slack sends it again.
            self.missed = True
            log("could not save an event", reason(error))
            return True
        if envelope.get("envelope_id"):
            acknowledge(envelope["envelope_id"])
        return True

    def receive(self, event):
        if event.get("type") in CHANNEL_EVENTS:
            # Not saved, because every new connection reads the list of channels anyway.
            self.channels_changed.set()
        elif event.get("type") == "message" and is_message(event):
            channel, ts = event.get("channel") or "", event["ts"]
            thread_ts = event.get("thread_ts") or ts
            if CHANNEL.fullmatch(channel) and TS.fullmatch(thread_ts):
                self.save(channel, ts, thread_ts)
        self.wake.set()

    # Messages waiting to be routed

    def waiting(self):
        return json.loads(self.state.get("waiting") or "[]")

    def save(self, channel, ts, thread_ts):
        """Remember a message until it is routed. Its text stays in Slack and is read from there."""
        with self.lock:
            waiting = self.waiting()
            if [channel, ts] not in [entry[:2] for entry in waiting] + self.routed():
                self.state.set("waiting", json.dumps([*waiting, [channel, ts, thread_ts, self.now()]]))
        self.state.saw(ts)

    def routed(self):
        """Messages routed so recently that the next catch-up reads them again."""
        return json.loads(self.state.get("routed") or "[]")

    def forget(self, channel, timestamps, routed):
        oldest = float(self.state.last_seen() or 0) - OVERLAP
        with self.lock:
            self.state.set("routed", json.dumps(
                [entry for entry in self.routed() if float(entry[1]) >= oldest]
                + [[channel, ts] for ts in timestamps if ts in routed]))
            self.state.set("waiting", json.dumps(
                [entry for entry in self.waiting() if entry[0] != channel or entry[1] not in timestamps]))

    def mark_gap(self):
        """Have the second thread read what was posted since the last message."""
        with self.lock:
            if not self.state.get("first_start"):
                self.state.set("first_start", self.now())
            # Kept until the catch-up is complete, because new messages move last_seen in the meantime.
            if not self.state.get("catch_up_from"):
                self.state.set("catch_up_from", max(
                    self.state.get("first_start"), float(self.state.last_seen() or 0) - OVERLAP))
            self.channels_changed.set()
            self.gap.set()
        self.wake.set()

    # The second thread

    def work(self):
        try:
            while True:
                self.wake.wait(self.work_once())
                self.wake.clear()
        except BaseException as error:
            log("the second thread ended", reason(error))
        finally:
            os._exit(1)  # without this thread nothing is routed; Docker or launchd starts it again

    def work_once(self):
        """Do everything that is due; returns how many seconds the next time can wait."""
        for step in (self.update_channels, self.join_again, self.catch_up, self.route_waiting,
                     self.check_sign_in):
            self.attempt(step)
        due = self.attempt(self.deliver)
        return MINUTE if due is None else min(max(due - self.now(), 1), MINUTE)

    def attempt(self, step):
        try:
            result = step()
        except Exception as error:
            if str(error) in REFUSED:
                self.refused.add(step.__name__)
            log(step.__name__, "failed", reason(error))
            return None
        self.refused.discard(step.__name__)
        return result

    def up_to_date(self):
        """Whether every address announced so far is known. Until then, an old one could be used."""
        return bool(self.last_frame and not self.channels_changed.is_set() and not self.to_read
                    and not self.state.get("catch_up_from"))

    def check_sign_in(self):
        if self.up_to_date():  # by then it has joined the channel in which it tells the owner
            self.worker.check_sign_in()

    def deliver(self):
        return self.worker.run_due() if self.up_to_date() else None

    def update_channels(self):
        """Join new channels, and keep the addresses in step with renamed and archived ones."""
        if not self.channels_changed.is_set():
            return
        self.channels_changed.clear()
        try:
            channels = list(self.slack.pages("conversations.list", "channels", types="public_channel",
                                             exclude_archived="true"))
            names = {item["id"]: item["name"] for item in channels}
            for channel, name in names.items():
                before = self.names.get(channel, name)
                address = self.state.address(before) if before != name else None
                if address:
                    self.state.set_address(name, *address)
            for inbox in self.state.inboxes():
                if inbox not in names.values():
                    self.state.forget_address(inbox)
            self.names = names
            self.to_read = {channel: since for channel, since in self.to_read.items() if channel in names}
            self.state.set("channels", json.dumps(names))
            self.unjoined = {}
            for item in channels:
                if not item.get("is_member"):
                    self.join(item["id"])
        except Exception:
            self.channels_changed.set()
            raise

    def join_again(self):
        for channel, (failures, at) in list(self.unjoined.items()):
            if self.now() >= at:
                self.join(channel, failures)

    def join(self, channel, failures=0):
        try:
            self.slack.call("conversations.join", channel=channel)
        except SlackError as error:
            log("could not join", channel, reason(error))
            self.unjoined[channel] = [failures + 1, self.now() + min(MINUTE * 2 ** failures, HOUR)]
            return
        self.unjoined.pop(channel, None)
        # Slack sends no events for what was posted before joining, such as a new session's address.
        self.to_read[channel] = max(self.state.get("first_start"), self.now() - 7 * DAY)

    def catch_up(self):
        """Read the channels that may hold messages for which no event came."""
        if self.channels_changed.is_set():
            return  # the list of channels is out of date
        if self.gap.is_set():
            since = self.state.get("catch_up_from")
            for channel in self.names:
                self.to_read[channel] = min(since, self.to_read.get(channel, since))
            self.gap.clear()  # before reading, so that a gap during it is noticed
            self.reading = True
        # An empty to_read can still need finishing: archiving the last unread channel empties it.
        if not self.to_read and not self.reading:
            return
        failed = None
        for channel, since in list(self.to_read.items()):
            try:
                self.read_channel(channel, since)
            except (SlackError, OSError) as error:
                if (str(error) in REFUSED or isinstance(error, RateLimited)
                        or isinstance(error, OSError) and self.now() - self.last_frame > MINUTE):
                    raise
                if str(error) not in GONE:
                    times = self.unreadable.setdefault(channel, [self.now(), self.now()])
                    # Once given up, it stays so until it can be read, or it would hold up each catch-up.
                    if times[1] - times[0] < HOUR and self.now() - times[1] > OFTEN:
                        times[0] = self.now()  # asleep or offline since
                    times[1] = self.now()
                    if times[1] - times[0] < HOUR:
                        failed = error  # the others are read first, so that several are waited out together
                        continue
                log("could not read", channel, reason(error))
            else:
                self.unreadable.pop(channel, None)
            del self.to_read[channel]
        if failed:
            raise failed
        with self.lock:
            if self.gap.is_set():
                return  # there was another gap meanwhile
            self.state.set("learned", True)
            self.state.set("catch_up_from", None)
        self.reading = False
        log("caught up")

    def read_channel(self, channel, since):
        """Learn the channel's address, and save its messages and replies since then."""
        # The very first time, an address can be anywhere in the history.
        oldest = f"{since - LOOK_BACK:.6f}" if self.state.get("learned") else "0"  # Slack refuses 0.000000
        for item in self.slack.pages("conversations.history", "messages", channel=channel, oldest=oldest):
            found = [item]
            # History holds only the first message of a thread, with the time of its latest reply.
            if item.get("reply_count") and float(item.get("latest_reply") or self.now()) > since:
                found = itertools.chain(found, self.slack.thread(channel, item["ts"], oldest=f"{since:.6f}"))
            for each in filter(is_message, found):
                self.learn(to_message(channel, self.names[channel], each))
                if float(each["ts"]) > since:
                    self.save(channel, each["ts"], each.get("thread_ts") or each["ts"])

    def route_waiting(self):
        """Route the saved messages, oldest first. Each stays saved until that has worked."""
        if not self.up_to_date():
            return
        threads = {}
        for channel, ts, thread_ts, saved_at in sorted(self.waiting(), key=lambda entry: float(entry[1])):
            threads.setdefault((channel, thread_ts), {})[ts] = saved_at
        for (channel, thread_ts), saved in threads.items():
            try:
                # Slack may list a message slightly after its event; one that stays missing was deleted.
                routed, patience = self.route_thread(channel, thread_ts, saved), MINUTE
            except Exception as error:
                silent = self.now() - self.last_frame > MINUTE
                if (str(error) in REFUSED or isinstance(error, RateLimited)
                        or isinstance(error, OSError) and silent):
                    raise  # not about this thread, so all of them wait, however long it takes
                log("could not route", channel, *saved, reason(error))
                routed, patience = (), MINUTE if str(error) in GONE else DAY
                if patience == DAY:
                    times = self.unroutable.setdefault(thread_ts, [self.now(), self.now()])
                    if self.now() - times[1] > HOUR:
                        times[0] = self.now()  # asleep or offline since
                    times[1] = self.now()
                    saved = dict.fromkeys(saved, times[0])
            else:
                self.unroutable.pop(thread_ts, None)
            done = [ts for ts, saved_at in saved.items() if ts in routed or self.now() - saved_at > patience]
            for ts in done:
                if ts not in routed:
                    log("gave up on", channel, ts)
            self.forget(channel, done, routed)

    def route_thread(self, channel, thread_ts, wanted):
        """Route the wanted messages of a thread; returns the timestamps of those that were there."""
        name = self.names.get(channel)
        if not name:
            name = self.slack.call("conversations.info", channel=channel)["channel"]["name"]
        found, earlier = [], []
        for item in self.slack.thread(channel, thread_ts):
            message = to_message(channel, name, item)
            if message.ts in wanted:
                found.append((message, list(earlier)))
                if len(found) == len(wanted):
                    break
            earlier.append(message.text[:SIGNED])
        for message, before in found:
            self.route(message, before)
        return {message.ts for message, _ in found}

    def route(self, message, earlier):
        # A notice outside a thread is for the owner, even in the broadcast channel.
        if self.learn(message) or (message.is_notice and not message.is_reply):
            return
        for inbox in recipients(message, earlier, self.state.inboxes(), self.config["broadcast_channel"]):
            result = self.state.queue(message, inbox)
            if result == "queued":
                log("queued", inbox, message.channel, message.ts)
            elif result == "thread limit":
                self.report_limit(message, inbox)
        self.report_missing_address(message)

    def learn(self, message):
        """Save the address if the message announces one; returns whether it does."""
        address = announcement(message)
        if address:
            self.state.set_address(message.channel_name, *address, message.ts)
        return bool(address)

    # Notices

    def report_limit(self, message, inbox):
        # Only from the copy that wakes this inbox, or there could be one from each.
        if not message.is_notice and self.state.address(inbox).place == self.place:
            self.notify(message, f"{inbox} won't be woken in this thread again, because it has been woken "
                                 "here too often. A new thread will wake it.")

    def report_missing_address(self, message):
        inbox, address = message.channel_name, self.state.address(message.channel_name)
        if (message.is_notice or address and (not self.places or address.place in self.places)
                or not inbox.startswith(tuple(self.config["report_missing_address"]))
                or inbox_of(signature(message.text), [inbox])):
            return
        # Once a day for each sender, because a sender learns it only from a notice in its own thread.
        sender = f"{message.channel} {(signature(message.text) or '')[:LONGEST_SIGNATURE]}"
        reported = {key: at for key, at in json.loads(self.state.get("reported") or "{}").items()
                    if self.now() - at < DAY}
        in_channel = [key for key in reported if key.split()[0] == message.channel]
        if sender in reported or len(in_channel) >= MAX_MISSING_ADDRESS_NOTICES:
            return
        self.notify(message, f"Nobody can be woken in {inbox}, because no session has announced an address "
                             "at a known place there. The message stays here, but may not be answered.")
        self.state.set("reported", json.dumps({**reported, sender: self.now()}))

    def notify(self, message, text):
        if message.channel == self.config["broadcast_channel"] and not message.is_reply:
            return  # one notice for each ended session would use up the sender's wakes in this thread
        self.post(message.channel, text, thread_ts=message.thread_ts)

    def owner_notice(self, text):
        self.post(self.config["notice_channel"], f"<@{self.config['owner']}> {text}")

    def post(self, channel, text, **arguments):
        self.slack.call("chat.postMessage", channel=channel, text=f"from {SERVICE}: {text}", **arguments)


def open_socket(slack):
    import websocket
    # Slack pings every few seconds, so a silent minute means a dead connection.
    return websocket.create_connection(slack.call("apps.connections.open")["url"], timeout=60)


def read(variable):
    return pathlib.Path(os.environ[variable]).read_text(encoding="utf-8").strip()


def main():
    folder = pathlib.Path(os.environ["STATE_DIR"])
    app, bot = Slack(read("SLACK_APP_TOKEN_FILE")), Slack(read("SLACK_BOT_TOKEN_FILE"))
    listener = Listener(json.loads(read("CONFIG_FILE")), State(folder / "state.db"), bot, folder)
    with open(folder / "lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("already running with this state folder")  # both would wake every session
        threading.Thread(target=listener.work, daemon=True).start()
        listener.listen(lambda: open_socket(app))


if __name__ == "__main__":
    main()
