import contextlib
import io
import json
import pathlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import delivery  # noqa: E402
from delivery import (  # noqa: E402
    DAY, NEW_ADDRESS_WAIT, REASONS, SIGNED_OUT_PAUSE, Outcome, SignIn, Worker, send, sign_in)
from routing import Message, address_request  # noqa: E402
from state import MAX_WAKES_PER_THREAD, State  # noqa: E402

# Stands in for the claude command: notes how it was called and answers from files next to it.
FAKE_CLAUDE = f"""#!{sys.executable}
import json, os, pathlib, sys
here = pathlib.Path(__file__).parent
if sys.argv[1:] == ["auth", "status"]:
    print((here / "status").read_text())
    sys.exit(1)
call = {{"arguments": sys.argv[1:], "folder": os.getcwd(), "input": sys.stdin.read()}}
(here / "call").write_text(json.dumps(call))
sys.stderr.write((here / "stderr").read_text())
sys.exit(1 if (here / "stderr").read_text() else 0)
"""
PREFIX = "Error: failed to send message to cloud session session_0123abc: "
PRIVATE = {"email": "someone@example.com", "orgName": "Example Org"}


class CommandTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name).resolve()
        self.claude = self.folder / "claude"
        self.claude.write_text(FAKE_CLAUDE)
        self.claude.chmod(0o700)
        (self.folder / "state").mkdir()
        environment = mock.patch.dict("os.environ", {
            "CLAUDE_BIN": str(self.claude), "STATE_DIR": str(self.folder / "state")})
        environment.start()
        self.addCleanup(environment.stop)
        self.status(loggedIn=True)

    def status(self, **values):
        (self.folder / "status").write_text(json.dumps({**PRIVATE, **values}))

    def send(self, stderr=""):
        (self.folder / "stderr").write_text(stderr)
        return send("session_0123abc", "wake; $(up)")

    def test_runs_the_command_without_a_shell_or_input(self):
        with mock.patch.object(delivery.subprocess, "run", wraps=subprocess.run) as run:
            self.assertEqual(self.send(), Outcome("sent"))
        options = run.call_args.kwargs
        self.assertEqual((options["stdin"], options["timeout"]), (subprocess.DEVNULL, 60))
        self.assertEqual(json.loads((self.folder / "call").read_text()), {
            "arguments": ["-p", "wake; $(up)", "--cloud", "session_0123abc"],
            "folder": str(self.folder / "state"), "input": ""})

    def test_known_failures(self):
        for text, kind in (
                ("cloud session session_0123abc is archived and cannot accept new messages", "gone"),
                ("Session not found: session_0123abc", "gone"),
                ("elevated session requires a trusted device (HTTP 403)", "refused"),
                ("session expired for trusted-device check", "old_sign_in")):
            self.assertEqual(self.send(PREFIX + text).kind, kind)

    def test_other_failures_depend_on_the_sign_in(self):
        self.assertEqual(self.send(PREFIX + "HTTP 500"), Outcome("retry", "exit code 1 HTTP 500"))
        self.status(loggedIn=False)
        self.assertEqual(self.send(PREFIX + "HTTP 401").kind, "signed_out")
        (self.folder / "status").write_text("not json")
        self.assertEqual(self.send(PREFIX + "HTTP 401").kind, "retry")

    def test_a_command_that_hangs_or_is_missing_is_tried_again(self):
        self.claude.write_text("#!/bin/sh\nexec sleep 20\n")
        with mock.patch.object(delivery, "TIMEOUT", 0.2):
            self.assertEqual(self.send(), Outcome("retry", "no answer in 0.2 seconds"))
        self.claude.unlink()
        self.assertEqual(self.send(), Outcome("retry", "could not start: FileNotFoundError"))

    def test_an_unknown_error_is_cut_down_before_it_is_logged(self):
        token = "sk-" + "a1" * 20
        detail = self.send(f"debug: Example Org\n{PREFIX}no access for someone@example.com at "
                           f"https://example.com/x with {token} " + "again " * 50).detail
        self.assertTrue(detail.startswith("exit code 1 no access for at with again"))
        self.assertLess(len(detail), 120)
        self.assertEqual(self.send("Example Org is unhappy").detail.strip(), "exit code 1")

    def test_reads_two_fields_of_the_sign_in(self):
        self.status(loggedIn=True, loginExpiresAt="2030-01-02T03:04:05.678Z")
        self.assertEqual(sign_in(), SignIn(True, datetime(2030, 1, 2, 3, 4, 5, 678000, timezone.utc)))
        self.status(loggedIn=True, loginExpiresAt="2030-01-02T03:04:05")
        self.assertEqual(sign_in().expires, datetime(2030, 1, 2, 3, 4, 5, tzinfo=timezone.utc))
        self.status(loggedIn=False, loginExpiresAt="soon")
        self.assertEqual(sign_in(), SignIn(False, None))

    def test_an_unreadable_sign_in_is_unknown(self):
        for text in ("", "someone@example.com", "[]", "{}", '{"loggedIn": "no"}'):
            (self.folder / "status").write_text(text)
            self.assertIsNone(sign_in(), text)
        self.claude.unlink()
        self.assertIsNone(sign_in())


class Crash(BaseException):
    """Ends the process as far as the worker is concerned."""


class WorkerCase(unittest.TestCase):
    helpers = {}

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path, self.time = pathlib.Path(folder.name) / "state.db", 1_000_000.0
        # Each send takes the next outcome; the last one repeats. A function runs during the send.
        self.outcomes, self.sent, self.notices, self.owner = [Outcome("sent")], [], [], []
        self.texts = []
        self.status = SignIn(True, None)
        self.output = io.StringIO()
        captured = contextlib.redirect_stderr(self.output)
        captured.__enter__()
        self.addCleanup(captured.__exit__, None, None, None)
        self.restart()
        self.state.set_address("cc-x", "session_a", "cloud", "1.0")

    def restart(self):
        self.state = State(self.path, now=lambda: self.time)
        self.addCleanup(self.state.close)
        self.worker = Worker(self.state, "cloud", self.notify, self.owner.append, helpers=self.helpers,
                             send=self.send, sign_in=lambda: self.status, now=lambda: self.time)

    def send(self, session, text):
        self.sent.append(session)
        self.texts.append(text)
        outcome = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        return outcome() if callable(outcome) else outcome

    def notify(self, message, text):
        self.notices.append((message.channel, message.thread_ts, text))

    def queue(self, ts="100.1", text="from cc-asker: private words", inbox="cc-x", thread=None):
        message = Message(channel="C1", channel_name="cc-x", ts=ts, thread_ts=thread or ts, text=text,
                          posted_by="Some App")
        self.assertEqual(self.state.queue(message, inbox), "queued")

    def announce(self, session, place, ts, outcome):
        """An outcome during which a new address arrives."""
        def during():
            self.state.set_address("cc-x", session, place, ts)
            return outcome
        return during


class DeliveryTest(WorkerCase):
    def test_delivers_once(self):
        self.assertIsNone(self.worker.run_due())
        self.queue()
        self.assertIsNone(self.worker.run_due())
        self.worker.run_due()
        self.assertEqual((self.sent, self.notices), (["session_a"], []))
        self.assertNotIn("private", self.output.getvalue())

    def test_retries_with_growing_pauses_then_tells_the_sender(self):
        self.outcomes = [Outcome("retry", "HTTP 500")]
        self.queue(thread="100.0")
        for pause in (30, 120, 600):
            self.assertEqual(self.worker.run_due(), self.time + pause)
            self.time += pause - 1
            self.worker.run_due()
            self.time += 1
            self.restart()
        self.assertEqual((len(self.sent), self.notices), (3, []))
        self.assertIsNone(self.worker.run_due())
        self.assertEqual(len(self.sent), 4)
        [(channel, thread, text)] = self.notices
        self.assertEqual((channel, thread), ("C1", "100.0"))
        self.assertIn("Not delivered to cc-x", text)

    def test_ended_and_refusing_sessions_fail_at_once(self):
        for ts, kind in (("100.1", "gone"), ("100.2", "refused")):
            self.outcomes = [Outcome(kind)]
            self.queue(ts=ts)
            self.assertIsNone(self.worker.run_due())
        self.assertEqual((len(self.sent), len(self.notices)), (2, 2))

    def test_a_retry_uses_the_address_announced_since(self):
        self.outcomes = [Outcome("retry"), Outcome("sent")]
        self.queue()
        self.time = self.worker.run_due()
        self.state.set_address("cc-x", "session_b", "cloud", "200.0")
        self.assertIsNone(self.worker.run_due())
        self.assertEqual((self.sent, self.notices), (["session_a", "session_b"], []))

    def test_a_failure_counts_only_for_the_address_it_was_about(self):
        for ts, kind in (("200.0", "gone"), ("300.0", "refused")):
            self.sent.clear()
            before = self.state.address("cc-x")
            self.outcomes = [self.announce(f"session_{kind}", "cloud", ts, Outcome(kind)), Outcome("sent")]
            self.queue(ts=ts)
            self.assertEqual(self.worker.run_due(), self.time)
            self.assertIsNone(self.worker.run_due())
            self.assertEqual((self.sent, self.notices), ([before.session, f"session_{kind}"], []))

    def test_the_last_attempt_also_gives_way_to_a_new_address(self):
        self.outcomes = [*[Outcome("retry")] * 3,
                         self.announce("session_b", "cloud", "200.0", Outcome("retry")), Outcome("sent")]
        self.queue()
        while (when := self.worker.run_due()) is not None:
            self.time = when
        self.assertEqual((self.sent, self.notices), (["session_a"] * 4 + ["session_b"], []))

    def test_a_session_somewhere_else_is_left_to_the_other_copy(self):
        self.state.set_address("cc-x", "session_b", "desk", "50.0")
        self.queue()
        self.assertIsNone(self.worker.run_due())
        self.assertEqual((self.sent, self.notices), ([], []))
        self.assertIn("not here cc-x C1 100.1 desk", self.output.getvalue())

    def test_messages_for_another_copy_do_not_use_up_the_wakes_here(self):
        self.state.set_address("cc-x", "session_b", "desk", "50.0")
        for i in range(MAX_WAKES_PER_THREAD + 1):
            self.queue(ts=f"100.{i + 1}", thread="100.0")
            self.worker.run_due()
        self.state.set_address("cc-x", "session_c", "cloud", "150.0")
        self.queue(ts="200.0", thread="100.0")
        self.worker.run_due()
        self.assertEqual((self.sent, self.notices), (["session_c"], []))

    def test_an_address_learned_late_still_shows_who_was_responsible(self):
        self.queue()
        self.state.set_address("cc-x", "session_b", "desk", "50.0")
        self.assertIsNone(self.worker.run_due())
        self.assertEqual((self.sent, self.notices), ([], []))

    def test_a_session_that_moves_during_a_retry_is_not_woken_here(self):
        self.outcomes = [Outcome("retry")]
        self.queue()
        self.queue(ts="100.2")
        self.time = self.worker.run_due()
        self.state.set_address("cc-x", "session_b", "desk", "200.0")
        self.assertIsNone(self.worker.run_due())
        self.assertEqual((self.sent, len(self.notices)), (["session_a"] * 2, 2))
        self.queue(ts="300.0")
        self.assertIsNone(self.worker.run_due())
        self.assertEqual((len(self.sent), len(self.notices)), (2, 2), "posted after the move")

    def test_a_channel_closed_during_a_retry_is_reported(self):
        self.outcomes = [Outcome("retry")]
        self.queue()
        self.time = self.worker.run_due()
        self.state.forget_address("cc-x")
        self.assertIsNone(self.worker.run_due())
        self.assertEqual((len(self.sent), len(self.notices)), (1, 1))

    def test_an_undelivered_notice_is_only_logged(self):
        self.outcomes = [Outcome("gone")]
        self.queue(text="from claude-listener: Not delivered")
        self.assertIsNone(self.worker.run_due())
        self.assertEqual(self.notices, [])
        self.assertIn("notice not delivered cc-x C1 100.1 gone", self.output.getvalue())

    def test_one_bad_message_does_not_hold_up_the_others(self):
        def broken():
            raise ValueError("private words")
        self.outcomes = [broken, Outcome("sent")]
        self.queue()
        self.queue(ts="100.2")
        self.assertEqual(self.worker.run_due(), self.time + 30)
        self.assertEqual(len(self.sent), 2)
        self.assertNotIn("private", self.output.getvalue())


class HelperTest(WorkerCase):
    """The session of cc-x has ended, and a helper can ask for its new address."""

    helpers = {"cc-x": "session_h"}

    def setUp(self):
        super().setUp()
        self.answers = {"session_a": Outcome("gone"), "session_h": Outcome("sent"),
                        "session_b": Outcome("sent")}
        self.outcomes = [self.answer]

    def answer(self):
        outcome = self.answers[self.sent[-1]]
        return outcome() if callable(outcome) else outcome

    def crash(self):
        raise Crash

    def test_an_address_announced_meanwhile_comes_first(self):
        self.answers["session_a"] = self.announce("session_b", "cloud", "200.0", Outcome("gone"))
        self.queue()
        self.assertEqual(self.worker.run_due(), self.time)
        self.assertIsNone(self.worker.run_due())
        self.assertEqual((self.sent, self.notices), (["session_a", "session_b"], []))

    def test_the_helper_gets_one_fixed_text_for_all_messages_that_wait(self):
        until = self.time + NEW_ADDRESS_WAIT
        self.queue()
        self.queue(ts="100.2")
        self.assertEqual(self.worker.run_due(), until)
        self.time += 60
        self.restart()
        self.queue(ts="100.3")
        self.assertEqual(self.worker.run_due(), until, "the deadline stays")
        self.time = until - 1
        self.assertEqual(self.worker.run_due(), until)
        self.assertEqual((self.sent, self.notices), (["session_a", "session_h"], []))
        self.assertEqual(self.texts[1], address_request("cc-x", "cloud"))
        self.assertEqual({delivery.attempt for delivery in self.state.due(until)}, {0})
        self.assertIn("helper sent cc-x C1 100.1", self.output.getvalue())
        self.assertNotIn("private", self.output.getvalue())

    def test_a_new_address_is_used_at_once(self):
        self.queue()
        self.queue(ts="100.2")
        self.worker.run_due()
        self.time += 1
        self.restart()
        self.state.set_address("cc-x", "session_b", "cloud", "200.0")
        self.assertIsNone(self.worker.run_due())
        self.assertEqual((self.sent, self.notices),
                         (["session_a", "session_h", "session_b", "session_b"], []))
        self.assertTrue(self.texts[2].startswith("Slack message for cc-x"))

    def test_an_old_address_read_again_changes_nothing(self):
        self.queue()
        until = self.worker.run_due()
        self.state.set_address("cc-x", "session_0", "cloud", "0.5")
        self.state.set_address("cc-x", "session_a", "cloud", "1.0")
        self.assertEqual(self.worker.run_due(), until)
        self.assertEqual(self.sent, ["session_a", "session_h"])

    def test_a_session_that_moved_elsewhere_ends_the_wait(self):
        self.queue()
        self.worker.run_due()
        self.state.set_address("cc-x", "session_b", "desk", "200.0")
        self.assertIsNone(self.worker.run_due())
        self.assertEqual([text for *_, text in self.notices], [f"Not delivered to cc-x: {REASONS['moved']}"])

    def test_without_an_answer_each_sender_is_told_once_and_a_new_message_asks_again(self):
        self.queue()
        self.queue(ts="100.2")
        self.time = self.worker.run_due()
        self.restart()
        self.assertIsNone(self.worker.run_due())
        self.assertIsNone(self.worker.run_due())
        self.assertEqual(self.sent, ["session_a", "session_h"])
        self.assertEqual([thread for _, thread, _ in self.notices], ["100.1", "100.2"])
        self.assertEqual({text for *_, text in self.notices},
                         {f"Not delivered to cc-x: {REASONS['unanswered']}"})
        self.assertIn("no new address cc-x C1 100.1", self.output.getvalue())
        self.queue(ts=f"{self.time}")
        self.assertEqual(self.worker.run_due(), self.time + NEW_ADDRESS_WAIT)
        self.assertEqual((self.sent, len(self.notices)), (["session_a", "session_h"] * 2, 2))

    def test_a_notice_that_fails_at_the_deadline_asks_nobody_again(self):
        self.queue()
        self.time = self.worker.run_due()
        with mock.patch.object(self.worker, "notify", side_effect=ConnectionError):
            for _ in range(5):
                self.time = self.worker.run_due()
        self.assertIsNone(self.worker.run_due())
        self.assertEqual((self.sent, len(self.notices)), (["session_a", "session_h"], 1))

    def test_an_answer_that_has_ended_too_is_not_asked_about_again(self):
        self.answers["session_b"] = Outcome("gone")
        self.queue()
        until = self.worker.run_due()
        self.time += 60
        self.state.set_address("cc-x", "session_b", "cloud", "200.0")
        self.assertEqual(self.worker.run_due(), until)
        self.assertEqual(self.worker.run_due(), until)
        self.time = until
        self.assertIsNone(self.worker.run_due())
        self.assertEqual((self.sent, len(self.notices)), (["session_a", "session_h", "session_b"], 1))

    def test_an_answer_that_ends_after_the_deadline_is_not_asked_about_for_the_same_message(self):
        self.queue()
        until = self.worker.run_due()
        self.answers["session_b"] = Outcome("retry")
        self.state.set_address("cc-x", "session_b", "cloud", "200.0")
        while self.time < until:
            self.time = self.worker.run_due()
        self.answers["session_b"] = Outcome("gone")
        self.assertIsNone(self.worker.run_due())
        self.assertEqual((self.sent.count("session_h"), len(self.notices)), (1, 1))

    def test_a_helper_that_cannot_be_reached_leaves_it_at_the_notice(self):
        def broken():
            raise ValueError("private words")
        outcomes = [Outcome(kind, "some detail")
                    for kind in ("gone", "refused", "signed_out", "old_sign_in", "retry")]
        for number, outcome in enumerate([*outcomes, broken], 1):
            with self.subTest(outcome=outcome):
                self.answers["session_h"] = outcome
                self.queue(ts=f"100.{number}")
                self.assertIsNone(self.worker.run_due())
                self.assertEqual(self.sent, ["session_a", "session_h"] * number)
                self.assertEqual(len(self.notices), number)
                self.assertEqual(self.notices[-1][2], f"Not delivered to cc-x: {REASONS['gone']}")
        for line in ("gone cc-x C1 100.1", "helper gone cc-x C1 100.1 some detail",
                     "helper refused cc-x C1 100.2", "helper retry cc-x C1 100.6 ValueError"):
            self.assertIn(line, self.output.getvalue())
        self.assertNotIn("private", self.output.getvalue())
        self.assertEqual(self.owner, [])

    def test_a_notice_never_asks_the_helper(self):
        notice = "from claude-listener: Not delivered"
        self.queue(text=notice)
        self.assertIsNone(self.worker.run_due())
        self.assertEqual((self.sent, self.notices), (["session_a"], []))
        self.queue(ts="100.2")
        self.time = self.worker.run_due()
        self.queue(ts="100.3", text=notice)
        self.queue(ts=f"{self.time}", text=notice)
        self.assertIsNone(self.worker.run_due())
        self.assertEqual((self.sent, len(self.notices)),
                         (["session_a", "session_a", "session_h", "session_a"], 1))

    def test_only_inboxes_with_a_helper_wait(self):
        self.helpers = {"cc-y": "session_h"}
        self.restart()
        self.queue()
        self.assertIsNone(self.worker.run_due())
        self.assertEqual((self.sent, len(self.notices)), (["session_a"], 1))

    def test_a_helper_taken_out_of_the_config_ends_the_wait_as_before(self):
        self.queue()
        self.time = self.worker.run_due()
        self.helpers = {}
        self.restart()
        self.assertIsNone(self.worker.run_due())
        self.assertEqual(self.sent, ["session_a", "session_h", "session_a"])
        self.assertEqual([text for *_, text in self.notices], [f"Not delivered to cc-x: {REASONS['gone']}"])

    def test_a_crash_while_asking_or_before_noting_it_asks_again(self):
        self.answers["session_h"] = self.crash
        self.queue()
        with self.assertRaises(Crash):
            self.worker.run_due()
        self.restart()
        self.answers["session_h"] = Outcome("sent")
        with mock.patch.object(self.state, "wait_until", side_effect=Crash), self.assertRaises(Crash):
            self.worker.run_due()
        self.restart()
        self.assertEqual(self.worker.run_due(), self.time + NEW_ADDRESS_WAIT)
        self.assertEqual((self.sent, self.notices), (["session_a", "session_h"] * 2, []))


class NothingIsLostTest(WorkerCase):
    def crash(self):
        raise Crash

    def test_a_crash_while_sending_or_before_noting_it_repeats_the_wake(self):
        self.outcomes = [self.crash, Outcome("sent")]
        self.queue()
        with self.assertRaises(Crash):
            self.worker.run_due()
        self.restart()
        with mock.patch.object(self.state, "finish", side_effect=Crash), self.assertRaises(Crash):
            self.worker.run_due()
        self.restart()
        self.assertIsNone(self.worker.run_due())
        self.assertEqual(len(self.sent), 3)

    def test_a_crash_around_the_notice_repeats_it(self):
        self.outcomes = [Outcome("gone")]
        self.queue()
        with mock.patch.object(self.worker, "notify", side_effect=Crash), self.assertRaises(Crash):
            self.worker.run_due()
        self.restart()
        with mock.patch.object(self.state, "fail", side_effect=Crash), self.assertRaises(Crash):
            self.worker.run_due()
        self.restart()
        self.assertIsNone(self.worker.run_due())
        self.assertEqual(len(self.notices), 2)

    def test_a_notice_that_slack_refuses_is_logged(self):
        self.outcomes = [Outcome("gone")]
        self.worker.notify = mock.Mock(side_effect=RuntimeError("private words"))
        self.queue()
        self.assertIsNone(self.worker.run_due())
        self.assertIn("the sender could not be told cc-x C1 100.1 gone RuntimeError", self.output.getvalue())
        self.assertNotIn("private", self.output.getvalue())

    def outage(self, hours):
        """Neither Claude nor Slack can be reached."""
        self.outcomes = [Outcome("retry")]
        until = self.time + hours * 3600
        with mock.patch.object(self.worker, "notify", side_effect=ConnectionError("private words")):
            while self.time < until:
                self.time = self.worker.run_due()
        self.assertNotIn("private", self.output.getvalue())

    def test_a_message_outlasts_an_outage(self):
        self.queue()
        self.outage(hours=5)
        self.outcomes = [Outcome("sent")]
        self.assertIsNone(self.worker.run_due())
        self.assertEqual(self.notices, [])

    def test_the_sender_is_told_once_after_an_outage(self):
        self.queue()
        self.outage(hours=5)
        self.assertIsNone(self.worker.run_due())
        self.assertEqual(len(self.notices), 1)

    def test_nobody_is_woken_while_the_outcome_cannot_be_saved(self):
        self.queue()
        with mock.patch.object(self.state, "write", side_effect=sqlite3.OperationalError("disk is full")):
            with self.assertRaises(sqlite3.OperationalError):
                self.worker.run_due()
        self.assertEqual(self.sent, [])
        self.assertIsNone(self.worker.run_due())
        self.assertEqual(self.sent, ["session_a"])


class SignedOutTest(WorkerCase):
    def setUp(self):
        super().setUp()
        self.outcomes = [Outcome("signed_out")]
        self.queue()
        self.queue(ts="100.2")

    def test_everything_waits_and_the_owner_is_told_once(self):
        for look in range(1, 9):
            self.assertEqual(self.worker.run_due(), self.time + SIGNED_OUT_PAUSE)
            self.queue(ts=f"{look}01.0")
            self.assertEqual(self.worker.run_due(), self.time + SIGNED_OUT_PAUSE)
            self.assertEqual(len(self.sent), look, "one attempt per pause")
            self.time += SIGNED_OUT_PAUSE
            if look % 3 == 0:
                self.restart()
        self.assertEqual((len(self.owner), self.notices), (1, []))
        self.assertEqual({delivery.attempt for delivery in self.state.due(self.time)}, {0})
        self.outcomes = [Outcome("sent")]
        self.sent.clear()
        self.assertIsNone(self.worker.run_due())
        self.assertEqual(len(self.sent), 10)

    def test_the_next_time_is_told_again(self):
        self.outcomes = [Outcome("signed_out"), Outcome("sent"), Outcome("signed_out")]
        self.time = self.worker.run_due()
        self.time = self.worker.run_due()
        self.assertEqual(len(self.owner), 2)

    def test_the_owner_is_told_later_if_that_fails(self):
        self.worker.owner_notice = mock.Mock(side_effect=OSError("private words"))
        self.time = self.worker.run_due()
        self.worker.owner_notice = self.owner.append
        self.worker.run_due()
        self.assertEqual(len(self.owner), 1)
        self.assertNotIn("private", self.output.getvalue())


class OldSignInTest(WorkerCase):
    """One session wants a newer sign-in than the others."""

    def setUp(self):
        super().setUp()
        self.state.set_address("cc-y", "session_y", "cloud", "1.0")
        self.outcomes = [lambda: Outcome("old_sign_in" if self.sent[-1] == "session_a" else "sent")]
        self.queue()
        self.queue(ts="100.2")

    def test_only_its_own_messages_wait(self):
        for look in range(1, 6):
            self.sent.clear()
            self.queue(ts=f"{look}01.0", inbox="cc-y")
            self.assertEqual(self.worker.run_due(), self.time + SIGNED_OUT_PAUSE)
            self.assertEqual(self.sent, ["session_a", "session_y"])
            self.time += SIGNED_OUT_PAUSE
        self.outcomes = [Outcome("sent")]
        self.sent.clear()
        self.assertIsNone(self.worker.run_due())
        self.assertEqual((self.sent, self.notices), (["session_a"] * 2, []))

    def test_the_owner_is_told_once_a_day(self):
        for _ in range(2 * DAY // SIGNED_OUT_PAUSE):
            self.worker.run_due()
            self.worker.check_sign_in()
            self.time += SIGNED_OUT_PAUSE
        self.assertEqual(len(self.owner), 2)
        self.assertIn("cc-x wants a newer Claude sign-in at cloud", self.owner[0])


class SignInReminderTest(WorkerCase):
    def expires_in(self, days):
        self.status = SignIn(True, datetime.fromtimestamp(self.time + days * DAY, timezone.utc))

    def test_reminds_at_five_days_and_at_one(self):
        self.expires_in(30.5)
        told = []
        for day in range(31):
            before = len(self.owner)
            self.worker.check_sign_in()
            self.restart()
            self.worker.check_sign_in()
            if len(self.owner) > before:
                told.append(30 - day)
            self.time += DAY
        self.assertEqual((told, len(self.owner)), ([5, 1], 2))
        self.expires_in(30)
        self.worker.check_sign_in()
        self.time += 28 * DAY
        self.worker.check_sign_in()
        self.assertEqual(len(self.owner), 3, "a new sign-in starts over")

    def test_looks_at_most_once_a_day_even_if_it_cannot_tell(self):
        self.worker.sign_in = mock.Mock(return_value=None)
        for _ in range(3):
            self.worker.check_sign_in()
        self.worker.sign_in.assert_called_once()
        self.time += DAY
        self.worker.check_sign_in()
        self.assertEqual((self.worker.sign_in.call_count, self.owner), (2, []))

    def test_a_missing_sign_in_is_told_once(self):
        self.status = SignIn(False, None)
        self.worker.check_sign_in()
        self.outcomes = [Outcome("signed_out")]
        self.queue()
        self.worker.run_due()
        self.assertEqual(len(self.owner), 1)

    def test_a_new_sign_in_ends_it_even_if_no_message_came(self):
        for signed_in in (False, True, False):
            self.status = SignIn(signed_in, None)
            self.worker.check_sign_in()
            self.time += DAY
        self.assertEqual(len(self.owner), 2)


if __name__ == "__main__":
    unittest.main()
