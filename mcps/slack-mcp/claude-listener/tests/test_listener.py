import functools
import io
import json
import pathlib
import sys
import tempfile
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
from listener import DAY, MINUTE, Slack, SlackError  # noqa: E402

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
        if method in self.failures:
            raise self.failures[method]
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
        self.acks, self.woken, self.outcome = [], [], Outcome("sent")
        self.open()

    def open(self):
        """A new process: only what is on disk survives."""
        self.state = state.State(self.folder / "state.db", now=self.clock)
        self.addCleanup(self.state.close)
        signed_in = SignIn(True, datetime.fromtimestamp(NOW, timezone.utc) + timedelta(days=900))
        worker = functools.partial(Worker, send=self.deliver, sign_in=lambda: signed_in, now=self.clock)
        self.listener = listener.Listener(CONFIG, self.state, self.slack, self.folder, worker, now=self.clock)

    def deliver(self, session, text):
        self.woken.append((session, text.split("Message: ")[1].split("\n")[0]))
        return self.outcome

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
        self.assertEqual(len(self.woken), 2)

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
        for error in (TimeoutError(), ConnectionError("rate limited"), SlackError("internal_error")):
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
            self.clock.time += DAY + 1
            self.settle()
        self.assertEqual(self.listener.waiting(), [])
        self.assertNotIn("private", str(self.logged))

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
        missed += [self.slack.post("CTASK", "from cc-other: reply", old) for _ in range(3)]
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
    def test_a_missing_address_is_reported_in_the_thread_once_a_day(self):
        self.start()
        ts = self.slack.post("CDUET", "from cc-task: hi")
        self.slack.post("CDUET", "from cc-task: hello?")
        self.settle()
        [notice] = self.notices()
        self.assertEqual((notice["channel"], notice["thread_ts"]), ("CDUET", ts))
        self.assertTrue(notice["text"].startswith("from claude-listener:"))
        self.assertEqual([session for session, _ in self.woken], ["session_cctask"], "the sender hears of it")
        self.clock.time += DAY
        self.slack.post("CDUET", "from cc-task: hi again")
        self.settle()
        self.assertEqual(len(self.notices()), 2)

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
        self.outcome = Outcome("gone")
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


class SlackTest(Case):
    def setUp(self):
        super().setUp()
        self.pauses, self.requests = [], []
        self.real = Slack("xoxb-secret", sleep=self.pauses.append)

    def answer(self, *answers):
        def urlopen(request, timeout):
            self.requests.append(request)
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
        with self.answer(*[self.error(429)] * listener.ATTEMPTS), self.assertRaises(ConnectionError):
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
