import fcntl
import functools
import io
import json
import pathlib
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import delivery  # noqa: E402
import listener  # noqa: E402
import state  # noqa: E402
from delivery import Outcome, SignIn, Worker  # noqa: E402
from listener import DAY, HOUR, MINUTE, RateLimited, Slack, SlackError  # noqa: E402

NOW = 1_700_000_000
CONFIG = {"place": "cloud", "broadcast_channel": "CALL", "notice_channel": "COWNER", "owner": "UOWNER",
          "report_missing_address": ["to-duet", "cc-"]}
FRAMES = types.SimpleNamespace(ABNF=types.SimpleNamespace(OPCODE_TEXT=1, OPCODE_CLOSE=8, OPCODE_PING=9))


class FakeSlack(Slack):
    """A workspace in memory, with pages of two items."""

    def __init__(self, clock):
        super().__init__("xoxb-secret")
        self.clock, self.channels, self.messages = clock, {}, {}
        self.calls, self.failures, self.events = [], {}, []

    def add_channel(self, channel, name, member=False):
        self.channels[channel] = {"id": channel, "name": name, "is_member": member, "is_archived": False}
        self.messages.setdefault(channel, [])

    def post(self, channel, text, thread_ts=None, **fields):
        """Store a message; an event for it is waiting only if the bot is in the channel."""
        self.clock.time += 1
        item = {"type": "message", "ts": f"{self.clock.time:.6f}", "text": text, **fields}
        if thread_ts:
            item["thread_ts"] = thread_ts
        self.messages[channel].append(item)
        if self.channels[channel]["is_member"]:
            self.events.append({**item, "channel": channel})
        return item["ts"]

    def call(self, method, **arguments):
        self.calls.append((method, arguments))
        for key in (method, (method, arguments.get("channel")), (method, arguments.get("ts"))):
            if key in self.failures:
                raise self.failures[key]
        return {"ok": True, **getattr(self, method.replace(".", "_"))(**arguments)}

    @staticmethod
    def page(key, items, cursor):
        start = int(cursor or 0)
        following = str(start + 2) if len(items) > start + 2 else ""
        return {key: items[start:start + 2], "response_metadata": {"next_cursor": following}}

    def conversations_list(self, types, exclude_archived, limit, cursor=""):
        items = [item for item in self.channels.values() if not item["is_archived"]]
        return self.page("channels", items, cursor)

    def conversations_info(self, channel):
        if channel not in self.channels:
            raise SlackError("channel_not_found")
        return {"channel": self.channels[channel]}

    def conversations_join(self, channel):
        self.channels[channel]["is_member"] = True
        return {}

    def conversations_history(self, channel, oldest, limit, cursor=""):
        if oldest == "0.000000":  # as Slack does, though it takes "0"
            raise SlackError("invalid_ts_oldest")
        items = []
        for item in reversed(self.messages[channel]):
            replies = [each for each in self.messages[channel] if each.get("thread_ts") == item["ts"]]
            if replies:
                item = {**item, "reply_count": len(replies), "latest_reply": replies[-1]["ts"]}
            if "thread_ts" not in item and float(item["ts"]) > float(oldest):
                items.append(item)
        return self.page("messages", items, cursor)

    def conversations_replies(self, channel, ts, limit, oldest="0", cursor=""):
        items = [item for item in self.messages[channel] if item["ts"] == ts
                 or (item.get("thread_ts") == ts and float(item["ts"]) > float(oldest))]
        if not items:
            raise SlackError("thread_not_found")
        return self.page("messages", items, cursor)

    def chat_postMessage(self, channel, text, thread_ts=None):
        if not self.channels[channel].get("is_member"):
            raise SlackError("not_in_channel")
        self.post(channel, text, thread_ts, bot_profile={"name": "claude-listener"})
        return {}


class Clock:
    time = NOW

    def __call__(self):
        return self.time


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder, self.clock, self.logged = pathlib.Path(folder.name), Clock(), []
        for module in (listener, state, delivery):
            quiet = mock.patch.object(module, "log", lambda *parts: self.logged.append(parts))
            quiet.start()
            self.addCleanup(quiet.stop)
        self.slack = FakeSlack(self.clock)
        # Only to-duet is an inbox without an address that this copy reports.
        for channel, name in (("CTASK", "cc-task"), ("COTHER", "cc-other"), ("CDUET", "to-duet"),
                              ("CMUSE", "to-muse"), ("CALL", "all-agents"), ("COWNER", "owner")):
            self.slack.add_channel(channel, name)
        self.acks, self.woken, self.outcomes, self.sign_ins = [], [], {}, 0
        self.signed_in = SignIn(True, datetime.fromtimestamp(NOW, timezone.utc) + timedelta(days=900))
        self.open()

    def open(self):
        """A new process: only what is on disk survives."""
        self.state = state.State(self.folder / "state.db", now=self.clock)
        self.addCleanup(self.state.close)

        def sign_in():
            self.sign_ins += 1
            return self.signed_in

        worker = functools.partial(Worker, send=self.deliver, sign_in=sign_in, now=self.clock)
        self.listener = listener.Listener(CONFIG, self.state, self.slack, self.folder, worker, now=self.clock)

    def deliver(self, session, text):
        self.woken.append((session, text.partition("Message: ")[2].split("\n")[0]))
        return self.outcomes.get(session, Outcome("sent"))

    def hear(self, event):
        self.listener.handle({"type": "events_api", "envelope_id": "E1", "payload": {"event": event}},
                             self.acks.append)

    def connect(self):
        self.listener.handle({"type": "hello"}, self.acks.append)
        self.listener.last_frame = self.clock()
        self.settle()

    def settle(self):
        """Pass on events and do the work until nothing is left, so that a loop would never end."""
        for _ in range(20):
            events, self.slack.events = self.slack.events, []
            for event in events:
                self.hear(event)
            self.listener.work_once()
            if not self.slack.events:
                return
        self.fail("the listener keeps answering itself")

    def keep_trying(self, seconds, connected=True):
        """Pass the time in the small steps in which the second thread looks again."""
        for _ in range(seconds // MINUTE):
            self.clock.time += MINUTE
            if connected:
                self.listener.last_frame = self.clock()
            self.listener.work_once()
        self.settle()

    def go_offline(self, seconds):
        """Afterwards, the events of what is posted next can be dropped with `lose_events`."""
        self.clock.time += seconds

    def lose_events(self):
        self.slack.events = []

    def announce(self, channel, name, place="cloud"):
        session = f"session_{name.replace('-', '')}"
        return self.slack.post(channel, f"from {name}: hello\naddress: {session} {place}")

    def start(self):
        """Connected, with two sessions that announced themselves."""
        self.connect()
        self.announce("CTASK", "cc-task")
        self.announce("COTHER", "cc-other")
        self.settle()
        self.assertEqual(self.woken, [])

    def notices(self):
        return [arguments for method, arguments in self.slack.calls if method == "chat.postMessage"]


class ReceivingTest(Case):
    def test_a_message_wakes_the_inbox_it_is_in_and_its_text_is_not_saved(self):
        self.start()
        ts = self.slack.post("CTASK", "from cc-other: private words")
        self.settle()
        self.assertEqual(self.woken, [("session_cctask", ts)])
        for file in self.folder.iterdir():
            self.assertNotIn(b"private", file.read_bytes())
        self.assertNotIn("private", str(self.logged))

    def test_an_event_is_saved_and_acknowledged_without_asking_slack(self):
        self.start()
        self.slack.calls.clear()
        ts = self.slack.post("CTASK", "from cc-other: hi")
        self.acks.clear()
        self.hear(self.slack.events.pop())
        self.assertEqual((self.acks, self.slack.calls), (["E1"], []))
        self.assertEqual([entry[:2] for entry in self.listener.waiting()], [["CTASK", ts]])

    def test_a_restart_before_routing_loses_nothing(self):
        self.start()
        ts = self.slack.post("CTASK", "from cc-other: hi")
        self.hear(self.slack.events.pop())
        self.open()
        self.connect()
        self.assertEqual(self.woken, [("session_cctask", ts)])

    def test_a_resend_is_harmless(self):
        self.start()
        self.slack.post("CTASK", "from cc-other: hi")
        event = self.slack.events[0]
        self.hear(event)
        self.settle()
        self.hear(event)
        self.settle()
        self.assertEqual(len(self.woken), 1)

    def test_an_event_that_cannot_be_saved_is_not_acknowledged_and_found_later(self):
        self.start()
        lost = self.slack.post("CTASK", "from cc-other: one")
        self.acks.clear()
        with mock.patch.object(self.state, "set", side_effect=OSError("disk full")):
            self.hear(self.slack.events.pop())
        self.assertEqual(self.acks, [])
        following = self.slack.post("CTASK", "from cc-other: two")
        self.settle()
        self.assertEqual(self.acks, ["E1"])
        self.assertEqual(self.woken, [("session_cctask", lost), ("session_cctask", following)])

    def test_edits_joins_and_malformed_events_are_acknowledged_and_ignored(self):
        self.start()
        self.acks.clear()
        events = ({"subtype": "message_changed"}, {"subtype": "channel_join"}, {"ts": "../x"}, {"ts": None},
                  {"channel": "../x"}, {"thread_ts": "../x"}, {"type": "reaction_added"})
        for event in events:
            self.hear({"type": "message", "channel": "CTASK", "ts": f"{NOW}.000001", "text": "hi", **event})
        self.assertEqual(len(self.acks), len(events))
        self.assertEqual(self.listener.waiting(), [])

    def test_a_disconnect_notice_ends_the_connection(self):
        self.assertFalse(self.listener.handle({"type": "disconnect", "reason": "warning"}, self.acks.append))


class ThreadTest(Case):
    def test_a_reply_wakes_those_who_signed_before_it(self):
        self.start()
        question = self.slack.post("CMUSE", "from cc-task: a question")
        self.settle()
        answer = self.slack.post("CMUSE", "from Muse: an answer", question)
        self.slack.post("CMUSE", "from cc-other: me too", question)
        self.settle()
        self.assertEqual([session for session, ts in self.woken if ts == answer], ["session_cctask"])
        self.assertEqual(len(self.woken), 1)

    def test_a_long_thread_is_read_to_the_end(self):
        self.start()
        question = self.slack.post("CMUSE", "from cc-task: a question")
        for _ in range(4):
            last = self.slack.post("CMUSE", "from Muse: more", question)
            self.settle()
        self.assertEqual(self.woken[-1], ("session_cctask", last))

    def test_a_reply_waits_until_its_thread_can_be_read(self):
        self.start()
        question = self.slack.post("CMUSE", "from cc-task: a question")
        self.settle()
        for error in (TimeoutError(), RateLimited(), SlackError("internal_error")):
            with self.subTest(error=error):
                self.woken.clear()
                answer = self.slack.post("CMUSE", "from Muse: an answer", question)
                self.slack.failures["conversations.replies"] = error
                self.settle()
                self.clock.time += 2 * MINUTE
                self.settle()
                self.assertEqual(self.woken, [])
                self.slack.failures.clear()
                self.settle()
                self.assertEqual(self.woken, [("session_cctask", answer)])

    def test_one_unreadable_thread_does_not_hold_up_the_others_or_stay_forever(self):
        self.start()
        bad = self.slack.post("CTASK", "from cc-other: bad")
        good = self.slack.post("COTHER", "from cc-task: good")
        whole = self.listener.route_thread

        def route_thread(channel, thread_ts, wanted):
            if thread_ts == bad:
                raise ValueError("private words")
            return whole(channel, thread_ts, wanted)

        with mock.patch.object(self.listener, "route_thread", route_thread):
            self.settle()
            self.assertEqual(self.woken, [("session_ccother", good)])
            self.assertEqual(len(self.listener.waiting()), 1)
            self.keep_trying(DAY - HOUR)
            self.assertEqual(len(self.listener.waiting()), 1)
            self.keep_trying(HOUR + MINUTE)
        self.assertEqual(self.listener.waiting(), [])
        self.assertNotIn("private", str(self.logged))

    def test_a_thread_that_always_times_out_does_not_block_the_others(self):
        self.start()
        bad = self.slack.post("CTASK", "from cc-other: bad")
        self.slack.failures["conversations.replies", bad] = TimeoutError()
        good = self.slack.post("COTHER", "from cc-task: good")
        self.settle()
        self.assertEqual(self.woken, [("session_ccother", good)])
        self.keep_trying(2 * DAY, connected=False)
        self.assertEqual(len(self.listener.waiting()), 1, "Slack is silent too, so it isn't about the thread")
        self.keep_trying(DAY + 2 * MINUTE)
        self.assertEqual(self.listener.waiting(), [])

    def test_a_long_sleep_does_not_count_as_trying(self):
        self.start()
        ts = self.slack.post("CTASK", "from cc-other: hi")
        self.slack.failures["conversations.replies"] = TimeoutError()
        for _ in range(3):
            self.settle()
            self.go_offline(30 * HOUR)
            self.listener.last_frame = self.clock()
        self.slack.failures.clear()
        self.settle()
        self.assertEqual(self.woken, [("session_cctask", ts)])

    def test_nothing_is_routed_before_the_thread_has_been_read(self):
        self.start()
        question = self.slack.post("CMUSE", "from cc-task: hi")
        for _ in range(3):
            self.slack.post("CMUSE", "from Muse: hello", question)
        whole = self.slack.conversations_replies

        def only_the_first_page(cursor="", **arguments):
            if cursor:
                raise TimeoutError
            return whole(**arguments)

        with mock.patch.object(self.slack, "conversations_replies", only_the_first_page):
            self.settle()
            self.assertIsNone(self.state.next_due())
            self.assertEqual(self.woken, [])
        self.settle()
        self.assertEqual([session for session, _ in self.woken], ["session_cctask"])

    def test_a_refused_app_waits_for_its_repair_however_long_it_takes(self):
        self.start()
        ts = self.slack.post("CTASK", "from cc-other: hi")
        self.slack.failures["conversations.replies"] = SlackError("missing_scope")
        self.settle()
        self.clock.time += 3 * DAY
        self.listener.last_frame = self.clock()
        self.settle()
        self.slack.failures.clear()
        self.settle()
        self.assertEqual(self.woken, [("session_cctask", ts)])

    def test_a_thread_is_read_only_as_far_as_needed_and_kept_short(self):
        self.start()
        question = self.slack.post("CMUSE", "from cc-task: " + 1000 * "long ")
        answer = self.slack.post("CMUSE", "from Muse: an answer", question)
        for _ in range(6):
            self.slack.post("CMUSE", "from Muse: more", question)
        self.slack.calls.clear()
        with mock.patch.object(self.listener, "route") as route:
            self.assertEqual(self.listener.route_thread("CMUSE", question, {answer: 0}), {answer})
        self.assertEqual([method for method, _ in self.slack.calls], ["conversations.replies"])
        [[message, earlier]] = [call.args for call in route.call_args_list]
        self.assertEqual((message.ts, [len(text) for text in earlier]), (answer, [listener.SIGNED]))

    def test_files_and_replies_also_sent_to_the_channel_count_as_messages(self):
        self.start()
        question = self.slack.post("CMUSE", "from cc-task: a question")
        self.settle()
        for subtype in ("file_share", "bot_message", "thread_broadcast"):
            with self.subTest(subtype=subtype):
                self.woken.clear()
                ts = self.slack.post("CMUSE", "from Muse: an answer", question, subtype=subtype)
                self.settle()
                self.assertEqual(self.woken, [("session_cctask", ts)])

    def test_the_sender_is_named_by_slack_and_not_by_itself(self):
        for fields, name in (({"bot_profile": {"name": "Muse"}, "user": "U1", "bot_id": "B1"}, "Muse"),
                             ({"user": "U1", "bot_id": "B1", "username": "Boss"}, "U1"),
                             ({"bot_id": "B1", "username": "Boss"}, "B1"), ({"username": "Boss"}, "")):
            self.assertEqual(listener.to_message("CTASK", "cc-task", {"ts": "1.1", **fields}).posted_by, name)

    def test_a_message_that_slack_does_not_list_yet_gets_a_second_look(self):
        self.start()
        ts = self.slack.post("CTASK", "from cc-other: hi")
        late = self.slack.messages["CTASK"].pop()
        self.settle()
        self.slack.messages["CTASK"].append(late)
        self.settle()
        self.assertEqual(self.woken, [("session_cctask", ts)])

    def test_a_deleted_message_is_dropped(self):
        self.start()
        self.slack.post("CTASK", "from cc-other: hi")
        self.slack.messages["CTASK"].pop()
        self.settle()
        self.clock.time += MINUTE + 1
        self.settle()
        self.assertEqual((self.listener.waiting(), self.woken), ([], []))

    def test_a_message_given_up_on_too_early_is_found_by_the_next_catch_up(self):
        self.start()
        ts = self.slack.post("CTASK", "from cc-other: hi")
        late = self.slack.messages["CTASK"].pop()
        self.settle()
        self.clock.time += MINUTE + 1
        self.settle()
        self.slack.messages["CTASK"].append(late)
        self.connect()
        self.assertEqual(self.woken, [("session_cctask", ts)])

    def test_a_broadcast_wakes_every_inbox_but_the_sender(self):
        self.start()
        ts = self.slack.post("CALL", "from cc-task: news")
        self.settle()
        self.assertEqual(self.woken, [("session_ccother", ts)])


class CatchUpTest(Case):
    def test_the_first_start_learns_addresses_and_delivers_nothing(self):
        self.announce("CTASK", "cc-task")
        self.clock.time += 90 * DAY
        question = self.slack.post("CTASK", "from cc-other: old")
        for _ in range(3):
            self.slack.post("CTASK", "from cc-other: old reply", question)
        self.connect()
        self.assertEqual(self.state.address("cc-task").session, "session_cctask")
        self.assertEqual(self.woken, [])
        # Nor do the next ones, although catching up starts a little before the last message.
        self.go_offline(2 * MINUTE)
        self.connect()
        self.open()
        self.connect()
        self.assertEqual(self.woken, [])

    def test_an_interrupted_first_start_still_learns_old_addresses(self):
        self.announce("CTASK", "cc-task")
        self.clock.time += 90 * DAY
        self.slack.failures["conversations.history"] = TimeoutError()
        self.connect()
        self.slack.failures.clear()
        self.open()
        self.connect()
        self.assertEqual(self.state.inboxes(), ["cc-task"])

    def test_a_gap_is_read_with_every_page_and_replies_in_old_threads(self):
        self.start()
        old = self.slack.post("CTASK", "from cc-other: old thread")
        self.settle()
        self.woken.clear()
        self.clock.time += 20 * DAY
        self.slack.post("COTHER", "from cc-other: note to myself")
        self.settle()
        self.go_offline(3 * DAY)
        missed = [self.slack.post("CTASK", f"from cc-other: {i}") for i in range(5)]
        # One wake is enough for the three replies, because the session reads the whole thread.
        missed.append([self.slack.post("CTASK", "from cc-other: reply", old) for _ in range(3)][0])
        self.lose_events()
        self.connect()
        self.assertEqual(self.woken, [("session_cctask", ts) for ts in missed])

    def test_an_address_announced_during_the_gap_is_used(self):
        self.start()
        self.go_offline(DAY)
        ts = self.slack.post("CTASK", "from cc-other: hi")
        self.slack.post("CTASK", "from cc-task: moved\naddress: session_new cloud")
        self.lose_events()
        self.connect()
        self.assertEqual(self.woken, [("session_new", ts)])

    def test_nothing_is_routed_until_a_failed_catch_up_has_worked(self):
        self.start()
        self.go_offline(DAY)
        ts = self.slack.post("CTASK", "from cc-other: hi")
        self.slack.post("CTASK", "from cc-task: moved\naddress: session_new cloud")
        self.hear(self.slack.events[0])
        self.lose_events()
        self.listener.handle({"type": "hello"}, self.acks.append)
        get = self.state.get

        def broken(key):
            if key == "catch_up_from":
                raise OSError("disk error")
            return get(key)

        with mock.patch.object(self.state, "get", broken):
            self.listener.work_once()
        self.assertEqual(self.woken, [])
        self.settle()
        self.assertEqual(self.woken, [("session_new", ts)])

    def test_a_message_older_than_the_last_one_seen_is_found(self):
        self.start()
        lost = self.slack.post("CTASK", "from cc-other: lost")
        self.lose_events()
        seen = self.slack.post("COTHER", "from cc-task: seen")
        self.settle()
        self.go_offline(DAY)
        self.connect()
        self.assertEqual(self.woken, [("session_ccother", seen), ("session_cctask", lost)])

    def test_a_gap_of_seconds_is_read_too_and_repeats_nothing(self):
        self.start()
        before = self.slack.post("CTASK", "from cc-other: before")
        self.settle()
        self.go_offline(2)
        missed = self.slack.post("CTASK", "from cc-other: missed")
        self.lose_events()
        for _ in range(3):
            self.connect()
        self.assertEqual(self.woken, [("session_cctask", before), ("session_cctask", missed)])

    def test_new_messages_do_not_hide_a_gap_that_could_not_be_read(self):
        self.start()
        self.go_offline(DAY)
        missed = self.slack.post("CTASK", "from cc-other: missed")
        self.lose_events()
        self.slack.failures["conversations.history"] = TimeoutError()
        self.connect()
        self.clock.time += DAY
        live = self.slack.post("CTASK", "from cc-other: live")
        self.settle()
        self.assertEqual(self.woken, [], "the address may have changed during the gap")
        self.slack.failures.clear()
        self.open()
        self.settle()
        self.assertEqual(self.woken, [])
        self.connect()
        self.assertEqual(self.woken, [("session_cctask", missed), ("session_cctask", live)])

    def test_a_gap_during_a_catch_up_is_read_too(self):
        self.start()
        self.go_offline(DAY)
        self.listener.handle({"type": "hello"}, self.acks.append)
        read, late = self.listener.read_channel, []

        def read_channel(channel, since):
            read(channel, since)
            if len(late) < 5:
                late.append(self.slack.post("CTASK", "from cc-other: late"))
                self.lose_events()
                self.listener.mark_gap()

        with mock.patch.object(self.listener, "read_channel", read_channel):
            self.listener.work_once()
            self.assertTrue(self.state.get("catch_up_from"))
            self.settle()
            self.settle()
        self.assertEqual(self.woken, [("session_cctask", ts) for ts in late])
        self.assertIsNone(self.state.get("catch_up_from"))

    def test_reconnecting_repeats_nothing_after_a_quiet_time(self):
        self.start()
        self.slack.post("CTASK", "from cc-other: hi")
        self.slack.post("CDUET", "from cc-task: hi")
        self.settle()
        before = len(self.woken)
        for _ in range(3):
            self.clock.time += 20 * DAY
            self.connect()
        self.assertEqual((len(self.woken), len(self.notices())), (before, 1))

    def test_an_address_that_may_be_outdated_is_not_used(self):
        self.start()
        ts = self.slack.post("CTASK", "from cc-other: hi")
        self.hear(self.slack.events.pop())
        changed = threading.Event()
        changed.set()
        for name, value in (("last_frame", 0), ("to_read", {"CTASK": NOW}), ("channels_changed", changed)):
            with self.subTest(name=name), mock.patch.object(self.listener, name, value):
                self.listener.route_waiting()
                self.assertEqual(len(self.listener.waiting()), 1)
        self.listener.route_waiting()
        self.assertEqual(self.listener.waiting(), [])
        self.listener.last_frame = 0
        self.listener.work_once()
        self.assertEqual(self.woken, [], "waiting deliveries need the newest address too")
        self.connect()
        self.assertEqual(self.woken, [("session_cctask", ts)])

    def test_a_channel_with_a_lasting_error_is_skipped_after_an_hour(self):
        self.start()
        for error in SlackError("internal_error"), TimeoutError():
            with self.subTest(error=error):
                self.woken.clear()
                self.slack.failures["conversations.history", "CDUET"] = error
                self.connect()
                ts = self.slack.post("CTASK", "from cc-other: hi")
                self.settle()
                self.keep_trying(HOUR - 2 * MINUTE)
                self.assertEqual(self.woken, [])
                self.keep_trying(3 * MINUTE)
                self.assertEqual(self.woken, [("session_cctask", ts)])
                self.slack.failures.clear()
                self.connect()

    def test_a_channel_that_was_given_up_holds_up_no_later_catch_up(self):
        self.start()
        self.slack.failures["conversations.history", "CDUET"] = SlackError("internal_error")
        self.connect()
        self.keep_trying(HOUR + MINUTE)
        self.go_offline(DAY)
        ts = self.slack.post("CTASK", "from cc-other: hi")
        self.connect()
        self.assertEqual(self.woken, [("session_cctask", ts)])

    def test_two_unreadable_channels_are_waited_out_together(self):
        self.start()
        for channel in "CDUET", "CMUSE":
            self.slack.failures["conversations.history", channel] = SlackError("internal_error")
        self.connect()
        ts = self.slack.post("CTASK", "from cc-other: hi")
        self.settle()
        self.keep_trying(HOUR + MINUTE)
        self.assertEqual(self.woken, [("session_cctask", ts)])

    def test_a_disk_that_is_full_at_the_end_of_a_catch_up_holds_up_nothing_later(self):
        self.start()
        self.go_offline(DAY)
        ts = self.slack.post("CTASK", "from cc-other: hi")
        self.lose_events()
        write = self.state.set

        def full(key, value):
            if key == "learned":
                raise OSError("disk full")
            write(key, value)

        with mock.patch.object(self.state, "set", full):
            self.connect()
        self.assertEqual(self.woken, [])
        self.keep_trying(MINUTE)
        self.assertEqual(self.woken, [("session_cctask", ts)])

    def test_a_long_sleep_between_two_failures_does_not_skip_the_channel(self):
        self.start()
        self.slack.failures["conversations.history", "CTASK"] = SlackError("internal_error")
        self.connect()
        self.go_offline(2 * HOUR)
        ts = self.slack.post("CTASK", "from cc-other: hi")
        self.lose_events()
        self.connect()
        self.slack.failures.clear()
        self.keep_trying(MINUTE)
        self.assertEqual(self.woken, [("session_cctask", ts)])

    def test_archiving_the_last_unread_channel_completes_the_catch_up(self):
        self.start()
        self.slack.failures["conversations.history", "COWNER"] = SlackError("internal_error")
        self.connect()
        self.assertEqual(list(self.listener.to_read), ["COWNER"])
        self.slack.channels["COWNER"]["is_archived"] = True
        self.hear({"type": "channel_archive", "channel": "COWNER", "user": "UOWNER"})
        self.settle()
        ts = self.slack.post("CTASK", "from cc-other: hi")
        self.settle()
        self.assertEqual(self.woken, [("session_cctask", ts)])

    def test_a_first_catch_up_is_not_taken_for_complete_while_its_gap_is_being_marked(self):
        self.slack.add_channel("CTASK", "cc-task", member=True)
        self.listener.names, self.listener.to_read = {"CTASK": "cc-task"}, {"CTASK": NOW}
        self.state.set("catch_up_from", NOW)
        with mock.patch.object(self.listener.gap, "is_set", side_effect=[False, True]):
            self.listener.catch_up()
        self.assertFalse(self.state.get("learned"))
        self.assertTrue(self.state.get("catch_up_from"))
        self.assertNotIn(("caught up",), self.logged)

    def test_no_channel_is_skipped_while_slack_is_silent_or_limits_the_rate(self):
        self.start()
        for error, connected in (TimeoutError(), False), (RateLimited(), True):
            with self.subTest(error=error):
                self.woken.clear()
                self.go_offline(DAY)
                ts = self.slack.post("CTASK", "from cc-other: hi")
                self.lose_events()
                self.slack.failures["conversations.history"] = error
                self.connect()
                self.keep_trying(3 * HOUR, connected)
                self.slack.failures.clear()
                self.keep_trying(MINUTE)
                self.assertEqual(self.woken, [("session_cctask", ts)])

    def test_no_channel_is_skipped_while_slack_refuses_the_app(self):
        self.start()
        self.go_offline(DAY)
        ts = self.slack.post("CTASK", "from cc-other: hi")
        self.lose_events()
        self.slack.failures["conversations.history"] = SlackError("missing_scope")
        self.connect()
        self.clock.time += 2 * HOUR
        self.settle()
        self.slack.failures.clear()
        self.settle()
        self.assertEqual(self.woken, [("session_cctask", ts)])

    def test_an_unreadable_channel_does_not_stop_the_catch_up(self):
        self.start()
        self.go_offline(DAY)
        ts = self.slack.post("COTHER", "from cc-task: hi")
        self.lose_events()
        history = self.slack.conversations_history

        def conversations_history(channel, **arguments):
            if channel == "CTASK":
                raise SlackError("not_in_channel")
            return history(channel, **arguments)

        self.slack.conversations_history = conversations_history
        self.connect()
        self.assertEqual(self.woken, [("session_ccother", ts)])


class ConfigTest(Case):
    def test_the_place_is_compared_in_lower_case(self):
        with mock.patch.dict(CONFIG, place="Cloud"):
            self.open()
        self.assertEqual(self.listener.worker.place, "cloud")

    def test_wrong_address_helpers_stop_it_at_the_start(self):
        for helpers in (None, "session_0123abc", ["to-duet"], {"to-duet": None},
                        {"to-duet": ["session_0123abc"]}, {"to-duet": ""}, {"to-duet": "--help"},
                        {"to-duet": "session_0123abc cloud"}):
            with (self.subTest(helpers), mock.patch.dict(CONFIG, address_helpers=helpers),
                  self.assertRaises((AttributeError, TypeError, ValueError))):
                self.open()
        example = json.loads((HERE / "config.example.json").read_text(encoding="utf-8"))
        for helpers in (example["address_helpers"], {"to-duet": "session_0123abc"}):
            with mock.patch.dict(CONFIG, address_helpers=helpers):
                self.open()
            self.assertEqual(self.listener.worker.helpers, helpers)


class ChannelTest(Case):
    def joined(self):
        return {channel for channel, item in self.slack.channels.items() if item["is_member"]}

    def test_joins_every_channel_at_the_start(self):
        self.connect()
        self.assertEqual(self.joined(), set(self.slack.channels))

    def test_joins_a_new_channel_and_reads_what_was_posted_before(self):
        self.start()
        self.slack.add_channel("CNEW", "cc-new")
        self.announce("CNEW", "cc-new")
        ts = self.slack.post("CNEW", "from cc-task: welcome")
        self.hear({"type": "channel_created", "channel": {"id": "CNEW", "name": "cc-new"}})
        self.settle()
        self.assertIn("CNEW", self.joined())
        self.assertEqual(self.woken, [("session_ccnew", ts)])

    def test_a_channel_that_cannot_be_joined_does_not_stop_the_others(self):
        self.slack.failures["conversations.join"] = SlackError("app_cannot_join_channel")
        self.connect()
        joins = [arguments for method, arguments in self.slack.calls if method == "conversations.join"]
        self.assertEqual(len(joins), len(self.slack.channels))
        self.assertIsNone(self.state.get("catch_up_from"))

    def test_a_refused_join_is_tried_again_with_growing_pauses(self):
        self.start()
        self.slack.failures["conversations.join"] = SlackError("internal_error")
        self.slack.add_channel("CNEW", "cc-new")
        self.announce("CNEW", "cc-new")
        ts = self.slack.post("CNEW", "from cc-task: welcome")
        self.hear({"type": "channel_created", "channel": {"id": "CNEW", "name": "cc-new"}})
        self.slack.calls.clear()
        self.settle()
        self.keep_trying(10 * MINUTE)
        joins = [arguments for method, arguments in self.slack.calls if method == "conversations.join"]
        self.assertEqual(len(joins), 4)  # after 0, 1, 3 and 7 minutes
        self.slack.failures.clear()
        self.keep_trying(5 * MINUTE)
        self.assertEqual(self.woken, [("session_ccnew", ts)])

    def test_an_archived_channel_loses_its_address(self):
        self.start()
        self.slack.channels["CTASK"]["is_archived"] = True
        self.hear({"type": "channel_archive", "channel": "CTASK", "user": "UOWNER"})
        self.settle()
        self.assertEqual(self.state.inboxes(), ["cc-other"])

    def test_a_renamed_channel_keeps_its_address_even_after_a_restart(self):
        self.start()
        self.go_offline(DAY)
        self.slack.channels["CTASK"]["name"] = "cc-renamed"
        self.open()
        self.connect()
        self.assertEqual(self.state.inboxes(), ["cc-other", "cc-renamed"])
        self.assertEqual(self.state.address("cc-renamed").session, "session_cctask")

    def test_a_failed_channel_list_is_read_again_and_forgets_nothing(self):
        self.start()
        self.slack.add_channel("CNEW", "cc-new")
        self.slack.failures["conversations.list"] = TimeoutError()
        self.hear({"type": "channel_created", "channel": {"id": "CNEW", "name": "cc-new"}})
        self.settle()
        self.assertEqual(self.state.inboxes(), ["cc-other", "cc-task"])
        self.slack.failures.clear()
        self.settle()
        self.assertIn("CNEW", self.joined())


class NoticeTest(Case):
    def test_a_missing_address_is_reported_in_the_thread_once_a_day_to_each_sender(self):
        self.start()
        ts = self.slack.post("CDUET", "from cc-task: hi")
        self.slack.post("CDUET", "from cc-task: hello?")
        self.settle()
        [notice] = self.notices()
        self.assertEqual((notice["channel"], notice["thread_ts"]), ("CDUET", ts))
        self.assertTrue(notice["text"].startswith("from claude-listener:"))
        self.assertEqual([session for session, _ in self.woken], ["session_cctask"], "the sender hears of it")
        self.slack.post("CDUET", "from cc-other: hi")
        self.settle()
        self.assertEqual([session for session, _ in self.woken], ["session_cctask", "session_ccother"])
        self.clock.time += DAY - MINUTE
        self.slack.post("CDUET", "from cc-task: anyone?")
        self.settle()
        self.assertEqual(len(self.notices()), 2)
        self.clock.time += 2 * MINUTE
        self.slack.post("CDUET", "from cc-task: hi again")
        self.settle()
        self.assertEqual(len(self.notices()), 3)

    def test_changing_the_signature_does_not_give_unlimited_notices(self):
        self.start()
        self.slack.add_channel("CIDLE", "cc-idle", member=True)
        for i in range(listener.MAX_MISSING_ADDRESS_NOTICES + 5):
            self.slack.post("CDUET", f"from someone{i}: hi")
        self.slack.post("CIDLE", "from someone0: hi")
        self.settle()
        self.assertEqual([notice["channel"] for notice in self.notices()].count("CDUET"),
                         listener.MAX_MISSING_ADDRESS_NOTICES)
        self.assertEqual(self.notices()[-1]["channel"], "CIDLE")

    def test_an_address_at_an_unknown_place_counts_as_missing(self):
        for places, expected in ((["cloud", "Desk"], 1), ([], 0)):
            with self.subTest(places=places), mock.patch.dict(CONFIG, places=places):
                self.open()
                self.connect()
                self.slack.calls.clear()
                self.announce("CTASK", "cc-task", "dekstop")
                self.announce("COTHER", "cc-other", "desk")
                self.slack.post("CTASK", f"from cc-other {expected}: hi")
                self.slack.post("COTHER", "from cc-task: hi")
                self.settle()
                self.assertEqual([notice["channel"] for notice in self.notices()], ["CTASK"] * expected)

    def test_a_broadcast_gives_no_notice_for_each_ended_session(self):
        self.start()
        self.outcomes["session_ccother"] = Outcome("gone")
        question = self.slack.post("CALL", "from cc-task: who is here?")
        self.settle()
        self.assertEqual(self.notices(), [])
        self.slack.post("CALL", "from cc-other: me", question)
        self.settle()
        self.slack.post("CALL", "from cc-task: great", question)
        self.settle()
        self.assertEqual(len(self.notices()), 1, "a reply is meant for those in the thread")

    def reach_the_limit(self):
        """Uses up cc-task's wakes in a thread that nobody else is woken in."""
        question = self.slack.post("CTASK", "from Muse: 1")
        self.settle()
        for i in range(2, state.MAX_WAKES_PER_THREAD + 1):
            self.slack.post("CTASK", f"from Muse: {i}", question)
            self.settle()
        self.assertEqual((len(self.woken), self.notices()), (state.MAX_WAKES_PER_THREAD, []))
        return question

    def test_the_thread_limit_is_reported_once_even_if_that_fails_at_first(self):
        self.start()
        question = self.reach_the_limit()
        self.slack.failures["chat.postMessage"] = TimeoutError()
        self.slack.post("CTASK", "from Muse: too many", question)
        self.settle()
        self.slack.failures.clear()
        self.slack.calls.clear()
        self.settle()
        self.slack.post("CTASK", "from Muse: more", question)
        self.settle()
        [notice] = self.notices()
        self.assertEqual(notice["thread_ts"], question)
        self.assertIn("cc-task won't be woken in this thread again", notice["text"])
        self.assertEqual(len(self.woken), state.MAX_WAKES_PER_THREAD)

    def test_the_thread_limit_is_not_reported_about_a_notice_or_by_another_copy(self):
        self.start()
        question = self.reach_the_limit()
        self.slack.post("CTASK", "from claude-listener: Not delivered", question)
        self.settle()
        self.assertEqual(self.notices(), [])
        message = listener.to_message("CTASK", "cc-task", {"ts": f"{NOW}.5", "text": "from Muse: hi"})
        with mock.patch.object(self.listener, "place", "desk"):
            self.listener.report_limit(message, "cc-task")
        self.assertEqual(self.notices(), [])
        self.listener.report_limit(message, "cc-task")
        self.assertEqual(len(self.notices()), 1)

    def test_other_channels_and_own_messages_are_not_reported(self):
        self.connect()
        self.slack.add_channel("CNEW", "cc-new", member=True)
        self.listener.channels_changed.set()
        self.slack.post("CALL", "from cc-task: hi")
        self.slack.post("CNEW", "from cc-new: starting")
        self.settle()
        self.assertEqual(self.notices(), [])

    def test_a_failed_delivery_is_reported_to_the_sender_without_a_loop(self):
        self.start()
        self.outcomes["session_cctask"] = Outcome("gone")
        self.slack.post("CTASK", "from cc-other: hi")
        self.settle()
        self.assertEqual(len(self.notices()), 1)

    def test_a_notice_from_another_copy_does_not_loop_either(self):
        self.start()
        ts = self.slack.post("CDUET", "from claude-listener: Nobody can be woken")
        self.slack.post("CDUET", "from claude-listener: Not delivered", ts)
        self.settle()
        self.assertEqual((self.notices(), self.woken), ([], []))

    def test_an_owner_notice_mentions_the_owner_and_wakes_nobody(self):
        self.start()
        with mock.patch.dict(self.listener.config, notice_channel="CALL"):
            self.listener.owner_notice("Sign in again.")
        self.settle()
        self.assertEqual(self.notices()[0]["text"], "from claude-listener: <@UOWNER> Sign in again.")
        self.assertEqual(self.woken, [])

    def test_a_notice_that_cannot_be_posted_raises(self):
        self.slack.failures["chat.postMessage"] = SlackError("not_in_channel")
        with self.assertRaises(SlackError):
            self.listener.owner_notice("Sign in again.")


class HelperTest(Case):
    """The session of to-duet has ended, and a helper can reach the one that took its place."""

    def setUp(self):
        super().setUp()
        with mock.patch.dict(CONFIG, address_helpers={"to-duet": "session_helper"}):
            self.open()
        self.start()
        self.slack.post("CDUET", "from Duet: hello\naddress: session_old cloud")
        self.settle()
        self.outcomes["session_old"] = Outcome("gone")

    def test_a_message_reaches_the_new_session_as_soon_as_it_has_an_address(self):
        ts = self.slack.post("CDUET", "from cc-task: private words")
        self.settle()
        self.assertEqual(self.woken, [("session_old", ts), ("session_helper", "")])
        self.slack.post("CDUET", "from to-duet:\naddress: session_new cloud")
        self.settle()
        self.assertEqual(self.woken[2:], [("session_new", ts)])
        self.assertEqual(self.notices(), [])
        self.assertNotIn("private", str(self.logged))

    def test_without_an_address_the_sender_is_told_once_and_that_starts_no_loop(self):
        ts = self.slack.post("CDUET", "from cc-task: hi")
        self.settle()
        self.keep_trying(delivery.NEW_ADDRESS_WAIT - MINUTE)
        self.assertEqual(self.notices(), [])
        self.keep_trying(HOUR)
        self.assertEqual([notice["thread_ts"] for notice in self.notices()], [ts])
        self.assertEqual([session for session, _ in self.woken].count("session_helper"), 1)


class FakeSocket:
    def __init__(self, *frames):
        self.frames, self.sent, self.closed = list(frames), [], False

    def recv_data_frame(self, control_frame):
        assert control_frame
        opcode, data = self.frames.pop(0)
        return opcode, types.SimpleNamespace(data=data)

    def send(self, text):
        self.sent.append(json.loads(text))

    def close(self):
        self.closed = True


class ConnectionTest(Case):
    def test_events_are_acknowledged_and_every_frame_shows_it_is_alive(self):
        event = {"type": "message", "channel": "CTASK", "ts": f"{NOW}.000001", "text": "hi"}
        envelope = {"type": "events_api", "envelope_id": "E7", "payload": {"event": event}}
        socket = FakeSocket((1, json.dumps({"type": "hello"})), (9, b""), (1, json.dumps(envelope)), (8, b""))
        with mock.patch.dict(sys.modules, websocket=FRAMES):
            self.listener.hold(socket)
        self.assertEqual((socket.sent, socket.closed), ([{"envelope_id": "E7"}], True))
        self.assertTrue((self.folder / "alive").exists())
        self.assertEqual(self.listener.last_frame, self.clock())

    def hold(self, *frames):
        with mock.patch.dict(sys.modules, websocket=FRAMES):
            self.listener.hold(FakeSocket(*frames, (8, b"")))
        alive = self.folder / "alive"
        touched = alive.exists()
        alive.unlink(missing_ok=True)
        return touched

    def test_a_ping_shows_it_is_alive_unless_slack_refuses_the_app(self):
        self.start()
        self.assertTrue(self.hold((9, b"")))
        self.assertFalse(self.hold())
        self.slack.failures["conversations.list"] = SlackError("invalid_auth")
        self.connect()
        self.assertFalse(self.hold((9, b"")))
        self.slack.failures["conversations.list"] = SlackError("internal_error")
        self.listener.refused.clear()
        self.settle()
        self.assertTrue(self.hold((9, b"")), "only a person can repair a refused app")
        self.slack.failures["conversations.list"] = SlackError("invalid_auth")
        self.settle()
        self.slack.failures.clear()
        self.settle()
        self.assertTrue(self.hold((9, b"")))

    def test_a_ping_does_not_show_it_is_alive_while_events_cannot_be_saved(self):
        self.start()
        event = {"type": "message", "channel": "CTASK", "ts": f"{NOW + 99}.000001", "text": "hi"}
        frame = (1, json.dumps({"type": "events_api", "envelope_id": "E7", "payload": {"event": event}}))
        with mock.patch.object(self.state, "set", side_effect=OSError("disk full")):
            self.assertFalse(self.hold(frame, (9, b"")))
        self.assertTrue(self.hold(frame, (9, b"")))

    def test_the_socket_has_a_timeout(self):
        create, app = mock.Mock(), mock.Mock()
        app.call.return_value = {"ok": True, "url": "wss://example.com"}
        with mock.patch.dict(sys.modules, websocket=types.SimpleNamespace(create_connection=create)):
            listener.open_socket(app)
        create.assert_called_once_with("wss://example.com", timeout=MINUTE)

    def test_a_connection_whose_gap_cannot_be_saved_is_dropped(self):
        socket = FakeSocket((1, json.dumps({"type": "hello"})), (9, b""))
        with mock.patch.dict(sys.modules, websocket=FRAMES), mock.patch.object(
                self.state, "set", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.listener.hold(socket)
        self.assertTrue(socket.closed)
        self.assertFalse((self.folder / "alive").exists())

    def test_reconnects_with_growing_pauses_that_a_steady_connection_resets(self):
        class Stop(BaseException):
            pass

        switched_off = (1, json.dumps({"type": "disconnect", "reason": "link_disabled"}))
        pauses, steady = [], [False] * 7 + [True, False, None]

        def connect():
            if not steady:
                raise Stop
            now = steady.pop(0)
            if now is None:
                return FakeSocket(switched_off)
            if not now:
                raise ConnectionError("wss://example.com/?ticket=secret")
            self.clock.time += 2 * MINUTE
            self.listener.last_frame = self.clock()
            return FakeSocket((8, b""))

        self.listener.sleep = pauses.append
        with mock.patch.dict(sys.modules, websocket=FRAMES), self.assertRaises(Stop):
            self.listener.listen(connect)
        self.assertEqual(pauses, [2, 4, 8, 16, 32, 60, 60, 1, 2, 60])
        self.assertIn("switched off", str(self.logged))
        self.assertNotIn("ticket", str(self.logged))


class Ended(BaseException):
    pass


class SecondThreadTest(Case):
    def test_an_event_wakes_it_and_it_ends_the_process_when_it_ends(self):
        self.start()
        codes, passes, work_once = [], [], self.listener.work_once

        def counted():
            passes.append(1)
            return work_once()

        with (mock.patch.object(self.listener, "work_once", counted), mock.patch("os._exit", codes.append),
              mock.patch.object(listener, "log", side_effect=OSError("disk full")) as log):
            thread = threading.Thread(target=self.work_quietly, daemon=True)
            thread.start()
            for _ in range(2):
                log.side_effect = None
                self.woken.clear()
                self.slack.post("CTASK", "from cc-other: hi")
                self.hear(self.slack.events.pop())
                until = time.monotonic() + 5
                while not self.woken and time.monotonic() < until:
                    time.sleep(0.01)
                self.assertEqual(len(self.woken), 1)
            time.sleep(0.1)
            self.assertLess(len(passes), 10, "it sleeps when nothing is due")
            log.side_effect = OSError("disk full")
            self.listener.work_once = mock.Mock(side_effect=Ended)
            self.listener.wake.set()
            thread.join(5)
        self.assertEqual(codes, [1])

    def work_quietly(self):
        try:
            self.listener.work()
        except OSError:
            pass  # the real process has ended by now

    def test_waits_for_the_next_retry_but_never_long(self):
        self.start()
        self.assertEqual(self.listener.work_once(), MINUTE)
        self.outcomes["session_cctask"] = Outcome("retry")
        self.slack.post("CTASK", "from cc-other: hi")
        self.settle()
        self.assertEqual(self.listener.work_once(), delivery.RETRY_AFTER[0])

    def test_looks_at_the_sign_in(self):
        self.start()
        self.assertEqual(self.sign_ins, 1)
        self.clock.time += DAY + 1
        self.listener.work_once()
        self.assertEqual(self.sign_ins, 2)

    def test_a_first_start_without_a_sign_in_tells_the_owner(self):
        self.signed_in = SignIn(False, None)
        self.listener.work_once()  # the second thread is running before Slack answers
        self.connect()
        self.assertEqual([notice["channel"] for notice in self.notices()], [CONFIG["notice_channel"]])
        self.assertEqual(self.listener.worker.state.get("told signed_out"), True)


class ProcessTest(Case):
    def test_a_second_one_on_the_same_state_folder_refuses_to_start(self):
        for name in ("app", "bot"):
            (self.folder / name).write_text("token\n")
        (self.folder / "config.json").write_text(json.dumps(CONFIG))
        environment = {"CONFIG_FILE": str(self.folder / "config.json"), "STATE_DIR": str(self.folder / "own"),
                       "SLACK_APP_TOKEN_FILE": str(self.folder / "app"),
                       "SLACK_BOT_TOKEN_FILE": str(self.folder / "bot")}
        with (mock.patch.dict("os.environ", environment), mock.patch.object(listener.Listener, "work"),
              mock.patch.object(listener.Listener, "listen") as listen,
              mock.patch.object(listener, "State", self.own_state)):
            listener.main()
            listen.assert_called_once()
            with open(self.folder / "own" / "lock", "w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                with self.assertRaises(SystemExit):
                    listener.main()
            listen.assert_called_once()

    def own_state(self, path):
        opened = state.State(path)
        self.addCleanup(opened.close)
        return opened


class SlackTest(Case):
    def setUp(self):
        super().setUp()
        self.pauses, self.requests = [], []
        self.real = Slack("xoxb-secret", sleep=self.pauses.append)

    def answer(self, *answers):
        def urlopen(request, timeout):
            self.requests.append(request)
            self.assertTrue(0 < timeout <= MINUTE)
            answer = answers[len(self.requests) - 1]
            if isinstance(answer, Exception):
                raise answer
            return io.BytesIO(json.dumps(answer).encode())
        return mock.patch("urllib.request.urlopen", urlopen)

    @staticmethod
    def error(code, **headers):
        return urllib.error.HTTPError("https://slack.com", code, "", headers, io.BytesIO())

    def test_waits_as_long_as_slack_asks(self):
        with self.answer(self.error(429, **{"Retry-After": "7"}), {"ok": True, "url": "x"}):
            self.assertEqual(self.real.call("auth.test")["url"], "x")
        self.assertEqual(self.pauses, [7])

    def test_gives_up_on_a_lasting_limit_and_on_other_errors(self):
        with self.answer(*[self.error(429)] * listener.ATTEMPTS), self.assertRaises(RateLimited):
            self.real.call("auth.test")
        self.requests.clear()
        with self.answer(self.error(500)), self.assertRaises(OSError):
            self.real.call("auth.test")
        self.requests.clear()
        refused = {"ok": False, "error": "invalid_auth"}
        with self.answer(refused), self.assertRaisesRegex(SlackError, "invalid_auth"):
            self.real.call("auth.test")
        self.assertNotIn("xoxb", str(self.logged))

    def test_follows_the_cursor_even_after_an_empty_page(self):
        with self.answer({"ok": True, "items": [1], "response_metadata": {"next_cursor": "a="}},
                         {"ok": True, "items": [], "response_metadata": {"next_cursor": "b"}},
                         {"ok": True, "items": [2]}):
            self.assertEqual(list(self.real.pages("x.list", "items")), [1, 2])
        self.assertEqual([request.data for request in self.requests],
                         [b"limit=200", b"limit=200&cursor=a%3D", b"limit=200&cursor=b"])
        self.assertEqual(self.requests[0].get_header("Authorization"), "Bearer xoxb-secret")


if __name__ == "__main__":
    unittest.main()
