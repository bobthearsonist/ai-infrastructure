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
        self.assertTrue(self.state.queue(message(ts="100.2", thread_ts="100.1"), "cc-x"))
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
        self.assertTrue(self.state.queue(message(), "cc-x"))
        self.assertTrue(self.state.queue(message(), "cc-y"))
        self.assertFalse(self.state.queue(message(), "cc-x"))
        first, second = self.due()
        self.state.finish(first.id)
        self.state.fail(second.id, "gone")
        self.assertEqual(self.due(), [])
        self.state = self.open()
        self.assertFalse(self.state.queue(message(), "cc-x"))
        self.assertFalse(self.state.queue(message(), "cc-y"))
        self.assertIsNone(self.state.next_due())

    def test_retries_wait_for_their_time_and_new_ones_do_not(self):
        self.assertIsNone(self.state.next_due())
        self.state.queue(message(), "cc-x")
        self.assertLessEqual(self.state.next_due(), self.time)
        self.state.retry_at(self.due()[0].id, 1030)
        self.assertEqual((self.due(), self.state.next_due()), ([], 1030))
        self.time = 1030
        self.assertEqual([delivery.attempt for delivery in self.due()], [1])


class ThreadLimitTest(Case):
    def fill(self, wakes):
        for i in range(wakes):
            self.assertTrue(self.state.queue(message(ts=f"200.{i + 1}", thread_ts="200.0"), "cc-x"))

    def test_holds_across_restarts_and_marks_the_last_wake(self):
        self.fill(MAX_WAKES_PER_THREAD - 1)
        for delivery in self.due():
            self.state.finish(delivery.id)
        self.state = self.open()
        self.assertTrue(self.state.queue(message(ts="201.0", thread_ts="200.0"), "cc-x"))
        self.assertEqual([delivery.last for delivery in self.due()], [True])
        self.log.assert_not_called()
        self.state = self.open()
        self.assertFalse(self.state.queue(message(ts="202.0", thread_ts="200.0"), "cc-x"))
        self.log.assert_called_once_with("thread limit reached", "cc-x", "C1", "202.0")

    def test_counts_each_inbox_and_thread_on_its_own(self):
        self.fill(MAX_WAKES_PER_THREAD)
        self.assertTrue(self.state.queue(message(ts="201.0", thread_ts="200.0"), "cc-y"))
        self.assertTrue(self.state.queue(message(ts="202.0", thread_ts="199.0"), "cc-x"))
        self.assertTrue(self.state.queue(message(ts="203.0", thread_ts="200.0", channel="C2"), "cc-x"))

    def test_a_failed_delivery_does_not_count(self):
        self.fill(MAX_WAKES_PER_THREAD)
        self.state.fail(self.due()[0].id, "gone")
        self.assertTrue(self.state.queue(message(ts="201.0", thread_ts="200.0"), "cc-x"))
        self.assertTrue(self.due()[-1].last)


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
