import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import listener  # noqa: E402
from listener import Inbox, Listener, Threads  # noqa: E402


def envelope(**event):
    event = {"type": "message", "channel": "MUSE", "ts": "1.1", "text": "hello", **event}
    return {"type": "events_api", "envelope_id": "E1", "payload": {"event": event}}


class ListenerTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.inbox, self.acks, self.woken = Inbox(folder.name), [], []
        self.listener = Listener({"muse_channel": "MUSE", "duet_channel": "DUET"}, self.inbox,
                                 Threads(folder.name), self.woken.append)

    def send(self, **event):
        return self.listener.handle(envelope(**event), self.acks.append)

    def test_saves_then_claims_once(self):
        self.assertTrue(self.send(thread_ts="0.9"))
        self.assertEqual(self.inbox.claim(), [{"channel": "MUSE", "ts": "1.1", "thread_ts": "0.9", "text": "hello"}])
        self.assertEqual(self.inbox.claim(), [])
        self.assertEqual(self.acks, ["E1"])

    def test_ignores_a_resend_before_and_after_the_claim(self):
        self.send(); self.send()
        self.assertEqual(len(self.inbox.claim()), 1)
        self.send()
        self.assertEqual(self.inbox.claim(), [])
        self.assertEqual(len(self.acks), 3)

    def test_does_not_acknowledge_an_unsaved_message(self):
        self.inbox.add = lambda event: (_ for _ in ()).throw(OSError("disk full"))
        with self.assertRaises(OSError):
            self.send()
        self.assertEqual(self.acks, [])

    def test_ignores_own_posts_edits_and_other_channels(self):
        for event in ({"text": "from Muse: hi"}, {"text": "*from Muse* hi"}, {"subtype": "message_changed"},
                      {"channel": "OTHER"}, {"ts": "../../x"}):
            self.send(**event)
        self.assertEqual(self.inbox.claim(), [])
        self.assertEqual(len(self.acks), 5)

    def test_bot_posts_reach_muse(self):
        self.send(subtype="bot_message", text="from Claude Code: hi")
        self.assertEqual(len(self.inbox.claim()), 1)

    def test_only_muse_posts_wake_duet_and_only_once(self):
        self.send(channel="DUET", text="from Claude Code: hi")
        self.send(channel="DUET", text="from Muse: hi", ts="2.2")
        self.send(channel="DUET", text="from Muse: hi", ts="2.2")
        self.assertEqual([event["ts"] for event in self.woken], ["2.2"])
        self.assertEqual(self.inbox.claim(), [])

    def test_duet_replies_reach_muse_only_in_its_own_threads(self):
        self.send(channel="DUET", text="from Muse: question", ts="2.2")
        self.send(channel="DUET", text="from Duet: answer", ts="2.3", thread_ts="2.2")
        self.send(channel="DUET", text="from Duet: for someone else", ts="3.3", thread_ts="3.2")
        self.assertEqual([m["ts"] for m in self.inbox.claim()], ["2.3"])

    def test_a_thread_stops_waking_duet_at_the_limit(self):
        for i in range(listener.MAX_WAKES_PER_THREAD + 3):
            self.send(channel="DUET", text="from Muse: again", ts=f"5.{i}", thread_ts="5.0")
        self.assertEqual(len(self.woken), listener.MAX_WAKES_PER_THREAD)

    def test_posts_are_labelled_once(self):
        with mock.patch("listener.post_json", return_value={"ok": True, "ts": "7.7"}) as sent:
            listener.post("tok", "MUSE", "1.1", "hi")
            listener.post("tok", "MUSE", None, "from Muse: hi")
        self.assertEqual([call.args[2] for call in sent.call_args_list],
                         [{"channel": "MUSE", "text": "from Muse: hi", "thread_ts": "1.1"},
                          {"channel": "MUSE", "text": "from Muse: hi"}])

    def test_disconnect_asks_for_a_reconnect(self):
        self.assertFalse(self.listener.handle({"type": "disconnect"}, self.acks.append))
        self.assertTrue(self.listener.handle({"type": "hello"}, self.acks.append))


if __name__ == "__main__":
    unittest.main()
