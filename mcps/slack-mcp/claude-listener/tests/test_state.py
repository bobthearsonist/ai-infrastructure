import io
import pathlib
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import state  # noqa: E402
from routing import Message  # noqa: E402
from state import KEEP, MAX_WAKES_PER_THREAD, Address, State  # noqa: E402


def message(ts="100.1", thread_ts=None, text="from cc-asker: private words", channel="C1"):
    return Message(channel=channel, channel_name="cc-x", ts=ts, thread_ts=thread_ts or ts, text=text,
                   posted_by="Some App")


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path, self.time = pathlib.Path(folder.name) / "new" / "state.db", 1000.0
        self.state = self.open()
        quiet = mock.patch.object(state, "log")
        self.log = quiet.start()
        self.addCleanup(quiet.stop)

    def open(self):
        opened = State(self.path, now=lambda: self.time)
        self.addCleanup(opened.close)
        return opened

    def due(self):
        return self.state.due(self.time)

    def queue(self, ts="100.1", thread_ts=None, inbox="cc-x", **fields):
        return self.state.queue(message(ts, thread_ts, **fields), inbox)

    def finish_all(self):
        for delivery in self.due():
            self.state.finish(delivery.id)


class AddressTest(Case):
    def test_the_newest_announcement_wins_in_any_order(self):
        self.state.set_address("cc-x", "session_b", "cloud", "20.5")
        self.state.set_address("cc-x", "session_a", "desk", "9.5")
        self.assertEqual(self.state.address("cc-x"), Address("session_b", "cloud", "20.5"))
        self.state.set_address("cc-x", "session_c", "desk", "100.5")
        self.assertEqual(self.open().address("cc-x"), Address("session_c", "desk", "100.5"))
        self.assertEqual([self.state.place_at("cc-x", ts) for ts in ("5.0", "9.5", "50.0", "200.0")],
                         [None, "desk", "cloud", "desk"])

    def test_a_forgotten_address_is_gone(self):
        self.state.set_address("cc-x", "session_a", "cloud", "1.0")
        self.state.set_address("cc-x", "session_b", "cloud", "2.0")
        self.state.set_address("cc-a", "session_c", "desk", "1.0")
        self.assertEqual(self.state.inboxes(), ["cc-a", "cc-x"])
        self.state.forget_address("cc-x")
        self.assertIsNone(self.state.address("cc-x"))
        self.assertEqual(self.state.inboxes(), ["cc-a"])
        self.assertEqual(self.state.place_at("cc-x", "3.0"), "cloud", "where it was stays known")
        self.state.set_address("cc-x", "session_b", "cloud", "2.0")
        self.assertEqual(self.state.address("cc-x").session, "session_b", "reopened and read again")


class QueueTest(Case):
    def test_keeps_what_a_wake_needs_but_not_the_text(self):
        self.assertEqual(self.queue(ts="100.2", thread_ts="100.1"), "queued")
        [delivery] = self.due()
        self.assertEqual(delivery.message, message(ts="100.2", thread_ts="100.1", text="from cc-asker:"))
        self.assertEqual((delivery.inbox, delivery.attempt, delivery.last), ("cc-x", 0, False))
        self.assertNotIn(b"private", self.path.read_bytes())

    def test_a_long_or_missing_signature(self):
        self.state.queue(message(text="from " + "word " * 25 + "secret: hello"), "cc-x")
        self.state.queue(message(ts="100.2", text="private words"), "cc-x")
        self.assertNotIn(b"secret", self.path.read_bytes())
        self.assertEqual(self.due()[1].message.text, "")

    def test_a_notice_is_still_known_as_one(self):
        self.state.queue(message(text="from claude-listener: not delivered"), "cc-x")
        self.assertTrue(self.due()[0].message.is_notice)

    def test_the_same_message_is_queued_once_per_inbox_even_when_done(self):
        self.assertEqual([self.queue(inbox=inbox) for inbox in ("cc-x", "cc-y", "cc-x")],
                         ["queued", "queued", "known"])
        first, second = self.due()
        self.state.finish(first.id)
        self.state.fail(second.id, "gone")
        self.assertEqual(self.due(), [])
        self.state = self.open()
        self.assertEqual([self.queue(), self.queue(inbox="cc-y")], ["known", "known"])
        self.assertIsNone(self.state.next_due())

    def test_retries_wait_for_their_time_and_new_ones_do_not(self):
        self.assertIsNone(self.state.next_due())
        self.state.queue(message(), "cc-x")
        self.assertLessEqual(self.state.next_due(), self.time)
        self.state.retry_at(self.due()[0].id, 1030)
        self.assertEqual((self.due(), self.state.next_due()), ([], 1030))
        self.time = 1030
        self.assertEqual([delivery.attempt for delivery in self.due()], [1])
        self.state.wait_until(self.due()[0].id, 1040)
        self.time = 1040
        self.assertEqual([delivery.attempt for delivery in self.due()], [1], "waiting is not an attempt")

    def test_only_what_an_inbox_has_waiting_until_then_is_brought_forward(self):
        for ts, inbox, when in (("1.0", "cc-x", 1300.25), ("2.0", "cc-x", 1300.25), ("3.0", "cc-x", 1030),
                                ("4.0", "cc-y", 1300.25)):
            self.queue(ts=ts, inbox=inbox)
            self.state.wait_until(self.due()[-1].id, when)
        self.state.finish(1)
        self.state = self.open()
        self.state.bring_forward("cc-x", 1300.25)
        self.assertEqual([delivery.message.ts for delivery in self.due()], ["2.0"])


class CoveredTest(Case):
    def test_one_waiting_wake_is_enough_for_a_thread(self):
        self.queue(ts="200.1", thread_ts="200.0")
        self.assertEqual(self.queue(ts="200.2", thread_ts="200.0"), "covered")
        self.assertEqual(self.queue(ts="200.2", thread_ts="200.0"), "known")
        self.assertEqual(self.queue(ts="200.2", thread_ts="200.0", inbox="cc-y"), "queued")
        self.assertEqual(self.queue(ts="200.3", thread_ts="199.0"), "queued")
        self.assertEqual(self.queue(ts="200.4", thread_ts="200.0", channel="C2"), "queued")
        self.assertEqual([delivery.message.ts for delivery in self.due()],
                         ["200.1", "200.2", "200.3", "200.4"])
        self.log.assert_called_once_with("covered by a waiting wake", "cc-x", "C1", "200.2")

    def test_a_wake_that_was_made_or_tried_covers_nothing(self):
        self.queue(ts="200.1", thread_ts="200.0")
        self.state.retry_at(self.due()[0].id, 0)
        self.assertEqual(self.queue(ts="200.2", thread_ts="200.0"), "queued")
        self.finish_all()
        self.assertEqual(self.queue(ts="200.3", thread_ts="200.0"), "queued")

    def test_a_waiting_notice_covers_nothing_but_can_be_covered(self):
        notice = "from claude-listener: Not delivered"
        self.queue(ts="200.1", thread_ts="200.0", text=notice)
        self.assertEqual(self.queue(ts="200.2", thread_ts="200.0"), "queued")
        self.assertEqual(self.queue(ts="200.3", thread_ts="200.0", text=notice), "covered")

    def test_a_waiting_broadcast_covers_no_replies(self):
        self.queue(ts="200.0", inbox="cc-y")  # posted in another channel than the inbox's own
        self.assertEqual(self.queue(ts="200.1", thread_ts="200.0", inbox="cc-y"), "queued")
        self.queue(ts="300.0")
        self.assertEqual(self.queue(ts="300.1", thread_ts="300.0"), "covered")


class ThreadLimitTest(Case):
    def fill(self, wakes):
        for i in range(wakes):
            self.assertEqual(self.queue(ts=f"200.{i + 1}", thread_ts="200.0"), "queued")
            self.last = self.due()[-1]
            self.state.finish(self.last.id)

    def test_holds_across_restarts_and_marks_the_last_wake(self):
        self.fill(MAX_WAKES_PER_THREAD - 1)
        self.assertFalse(self.last.last)
        self.state = self.open()
        self.assertEqual(self.queue(ts="201.0", thread_ts="200.0"), "queued")
        self.assertTrue(self.due()[0].last)
        self.finish_all()
        self.log.assert_not_called()
        self.state = self.open()
        self.assertEqual(self.queue(ts="202.0", thread_ts="200.0"), "thread limit")
        self.log.assert_called_once_with("thread limit reached", "cc-x", "C1", "202.0")
        self.assertIsNone(self.state.next_due())

    def test_only_the_first_message_over_the_limit_is_reported(self):
        self.fill(MAX_WAKES_PER_THREAD)
        notice = "from claude-listener: Not delivered"
        self.assertEqual(self.queue(ts="201.0", thread_ts="200.0", text=notice), "dropped")
        self.assertEqual(self.queue(ts="202.0", thread_ts="200.0"), "thread limit", "not used up by a notice")
        self.state = self.open()
        self.assertEqual(self.queue(ts="203.0", thread_ts="200.0"), "dropped")
        self.assertEqual(self.queue(ts="202.0", thread_ts="200.0"), "thread limit", "asked again")

    def test_counts_each_inbox_and_thread_on_its_own(self):
        self.fill(MAX_WAKES_PER_THREAD)
        self.assertEqual(self.queue(ts="201.0", thread_ts="200.0", inbox="cc-y"), "queued")
        self.assertEqual(self.queue(ts="202.0", thread_ts="199.0"), "queued")
        self.assertEqual(self.queue(ts="203.0", thread_ts="200.0", channel="C2"), "queued")

    def test_a_failed_delivery_does_not_count(self):
        self.fill(MAX_WAKES_PER_THREAD)
        self.state.fail(self.last.id, "gone")
        self.assertEqual(self.queue(ts="201.0", thread_ts="200.0"), "queued")
        self.assertTrue(self.due()[0].last)


class LogTest(unittest.TestCase):
    def test_a_full_disk_does_not_end_the_thread(self):
        full = mock.Mock(spec=io.StringIO)
        full.write.side_effect = OSError(28, "No space left on device")
        with mock.patch("sys.stderr", full):
            state.log("anything")
        full.write.assert_called()


class CleanupTest(Case):
    def test_only_closed_deliveries_are_removed_after_a_while(self):
        for ts in ("1.0", "2.0", "3.0"):
            self.state.queue(message(ts=ts), "cc-x")
        self.state.set_address("cc-x", "session_a", "cloud", "1.0")
        first, second, waiting = self.due()
        self.state.finish(first.id)
        self.state.fail(second.id, "gone")
        self.time += KEEP + 1
        self.state.queue(message(ts="4.0"), "cc-x")
        self.assertEqual(self.state.read("SELECT ts FROM deliveries ORDER BY id"), [("3.0",), ("4.0",)])
        self.assertIsNotNone(self.state.address("cc-x"))


class FlagTest(Case):
    def test_flags_and_the_newest_message_survive_a_restart(self):
        self.assertIsNone(self.state.last_seen())
        self.assertIsNone(self.state.get("told"))
        for ts in ("9.5", "100.5", "20.5"):
            self.state.saw(ts)
        self.state.set("told", 5)
        self.state = self.open()
        self.assertEqual((self.state.last_seen(), self.state.get("told")), ("100.5", 5))


class ThreadSafetyTest(Case):
    def test_one_thread_writes_while_another_delivers(self):
        total, delivered, errors = 200, [], []

        def receive():
            try:
                for i in range(total):
                    self.state.set_address("cc-x", f"session_{i}", "cloud", f"{i}.5")
                    self.state.queue(message(ts=f"{i}.6"), "cc-x")
                    self.state.saw(f"{i}.6")
            except Exception as error:
                errors.append(error)

        receiver = threading.Thread(target=receive)
        receiver.start()
        while receiver.is_alive() or self.state.next_due() is not None:
            for delivery in self.due():
                self.assertIsNotNone(self.state.address(delivery.inbox))
                delivered.append(delivery.message.ts)
                self.state.finish(delivery.id)
        self.assertEqual((errors, delivered), ([], [f"{i}.6" for i in range(total)]))


if __name__ == "__main__":
    unittest.main()
