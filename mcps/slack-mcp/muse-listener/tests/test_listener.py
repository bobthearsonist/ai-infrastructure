import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import listener  # noqa: E402
from store import LONGEST_WAIT, MAX_ATTEMPTS, MAX_WAKES_PER_THREAD, RETRY_AFTER, Store, check  # noqa: E402

FRAMES = types.SimpleNamespace(ABNF=types.SimpleNamespace(OPCODE_TEXT=1, OPCODE_CLOSE=8, OPCODE_PING=9))


def envelope(**event):
    event = {"type": "message", "channel": "MUSE", "ts": "1.1", "text": "hello", **event}
    return {"type": "events_api", "envelope_id": "E1", "payload": {"event": event}}


def age(path, seconds):
    then = time.time() - seconds
    os.utime(path, (then, then))


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store, self.acks = Store(folder.name), []
        self.listener = listener.Listener({"muse_channel": "MUSE", "broadcast_channel": "ALL"}, self.store)
        quiet = mock.patch.object(listener, "log")
        quiet.start()
        self.addCleanup(quiet.stop)

    def send(self, **event):
        return self.listener.handle(envelope(**event), self.acks.append)

    def due(self, **options):
        return [item["id"] for item in self.store.due(time.time(), **options)]


class RoutingTest(Case):
    def test_saves_a_pointer_without_the_text(self):
        self.send(ts="1.2", thread_ts="1.1", text="private words")
        self.assertEqual(self.store.due(time.time()), [{
            "id": "MUSE-1.2.json", "channel": "MUSE", "ts": "1.2", "thread_ts": "1.1",
            "last_in_thread": False, "attempt": 1, "gave_up": False}])
        self.assertNotIn("private", next(self.store.started.glob("*.json")).read_text())
        self.assertEqual(self.acks, ["E1"])

    def test_does_not_acknowledge_an_unsaved_message(self):
        with mock.patch.object(self.store, "add", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.send()
        self.assertEqual(self.acks, [])

    def test_a_resend_is_ignored_in_every_state(self):
        self.send(); self.send()
        self.assertEqual(self.due(), ["MUSE-1.1.json"])
        self.send()
        self.store.finish("MUSE-1.1.json")
        self.send()
        self.assertEqual(self.due(), [])

    def test_a_crash_before_counting_does_not_lose_the_reply(self):
        with mock.patch.object(self.store, "count_wake", side_effect=OSError), self.assertRaises(OSError):
            self.send(ts="1.2", thread_ts="1.1")
        self.send(ts="1.2", thread_ts="1.1")
        self.assertEqual(self.due(), ["MUSE-1.2.json"])

    def test_ignores_own_posts_edits_and_malformed_events(self):
        for event in ({"text": "from Muse: hi"}, {"text": "> *from Muse* hi"}, {"subtype": "message_changed"},
                      {"ts": "../../x"}, {"channel": "../x"}, {"thread_ts": "../x"}):
            self.send(**event)
        self.assertEqual(self.due(), [])

    def test_bot_posts_reach_muse(self):
        self.send(subtype="bot_message")
        self.assertEqual(self.due(), ["MUSE-1.1.json"])

    def test_broadcasts_wake_muse_but_their_replies_do_not(self):
        self.send(channel="ALL")
        self.send(channel="ALL", ts="1.2", thread_ts="1.1")
        self.assertEqual(self.due(), ["ALL-1.1.json"])

    def test_other_channels_reach_muse_only_in_threads_it_joined(self):
        self.send(channel="DUET", ts="2.1", text="from Muse: question")
        self.send(channel="DUET", ts="2.2", thread_ts="2.1")
        self.send(channel="DUET", ts="3.1")
        self.send(channel="DUET", ts="3.2", thread_ts="3.1")
        self.assertEqual(self.due(), ["DUET-2.2.json"])

    def test_a_thread_stops_waking_muse_at_the_limit(self):
        for i in range(MAX_WAKES_PER_THREAD + 3):
            self.send(ts=f"5.{i + 1}", thread_ts="5.0")
        items = self.store.due(time.time())
        self.assertEqual(len(items), MAX_WAKES_PER_THREAD)
        self.assertEqual([item["last_in_thread"] for item in items], [False] * (MAX_WAKES_PER_THREAD - 1) + [True])


class HandOverTest(Case):
    def test_an_unfinished_message_comes_back_until_the_limit(self):
        self.send()
        for attempt in range(1, MAX_ATTEMPTS + 1):
            self.assertEqual([(item["attempt"], item["gave_up"]) for item in self.store.due(time.time())],
                             [(attempt, False)])
            self.assertEqual(self.due(), [])
            age(self.store.started / "MUSE-1.1.json", RETRY_AFTER + 1)
        self.assertEqual([item["gave_up"] for item in self.store.due(time.time())], [True])
        self.assertEqual(self.due(), [])
        self.assertTrue((self.store.failed / "MUSE-1.1.json").exists())

    def test_a_finished_message_does_not_come_back(self):
        self.send(); self.due()
        self.assertTrue(self.store.finish("MUSE-1.1.json"))
        self.assertFalse(self.store.finish("MUSE-1.1.json"))
        self.assertFalse(self.store.finish("../../etc/passwd"))

    def test_a_dry_run_changes_nothing(self):
        self.send()
        self.assertEqual(self.due(dry_run=True), self.due(dry_run=True))
        check(self.store, time.time(), self.fail, dry_run=True)
        self.assertFalse(self.store.launches.exists())
        self.assertEqual(self.due(), ["MUSE-1.1.json"])


class LaunchTest(Case):
    def test_failed_launches_back_off_and_a_steady_run_resets_them(self):
        now = time.time()
        self.assertEqual(self.store.launch_due(now), 1)
        self.assertEqual(self.store.launch_due(now + 9), 0)
        self.assertEqual(self.store.launch_due(now + 10), 2)
        self.store.alive.touch()
        os.utime(self.store.alive, (now + 20, now + 20))
        self.assertEqual(self.store.launch_due(now + 21), 0, "a run of 10 seconds is a failure")
        self.assertEqual(self.store.launch_due(now + 30), 3)
        os.utime(self.store.alive, (now + 3600, now + 3600))
        self.assertEqual(self.store.launch_due(now + 3601), 1)

    def test_muse_is_told_rarely(self):
        launched, told, now = [], [], time.time()
        for i in range(40):
            result = check(self.store, now + i * LONGEST_WAIT, lambda: launched.append(1))
            if result:
                told.append(result["listener_down"]["launches"])
        self.assertEqual((len(launched), told), (40, [4, 8, 16, 32]))

    def test_a_running_listener_is_left_alone(self):
        lock = self.store.lock()
        self.assertIsNone(self.store.lock())
        self.assertIsNone(check(self.store, time.time(), self.fail))
        lock.close()


class FakeSocket:
    def __init__(self, *frames):
        self.frames, self.sent = list(frames), []

    def recv_data_frame(self, control_frame):
        assert control_frame
        opcode, data = self.frames.pop(0)
        return opcode, types.SimpleNamespace(data=data)

    def send(self, text):
        self.sent.append(json.loads(text))


class ConnectionTest(Case):
    def receive(self, *frames):
        socket = FakeSocket(*frames)
        with mock.patch.dict(sys.modules, {"websocket": FRAMES}):
            listener.receive(socket, self.listener, self.store)
        return socket

    def test_messages_are_saved_and_pings_keep_it_alive(self):
        socket = self.receive((1, json.dumps({"type": "hello"})), (9, b""), (1, json.dumps(envelope())),
                              (1, json.dumps({"type": "disconnect"})))
        self.assertEqual(socket.sent, [{"envelope_id": "E1"}])
        self.assertEqual(self.due(), ["MUSE-1.1.json"])
        self.assertLess(self.store.silent_for(time.time()), 5)

    def test_a_long_gap_asks_muse_to_catch_up(self):
        self.receive((8, b""))
        self.assertEqual(self.due(), [])
        age(self.store.alive, 3600)
        self.receive((8, b""))
        [item] = self.store.due(time.time())
        self.assertAlmostEqual(item["catch_up_since"], time.time() - 3600, delta=5)


class HookTest(unittest.TestCase):
    """Runs the real hook script against a stand-in for Muse's runtime."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = pathlib.Path(folder.name)
        for name in ("store.py", "listener.py"):
            (self.home / name).write_text((HERE / name).read_text())
        (self.home / "config.json").write_text('{"muse_channel": "MUSE", "app_credential": "none"}')
        (self.home / ".venv/bin").mkdir(parents=True)
        (self.home / ".venv/bin/python").symlink_to(sys.executable)
        (self.home / "runtime.sh").write_text('wake() { echo "WAKE $2"; }\nsilent() { echo "SILENT $2"; }\n')
        self.store = Store(self.home / "state")

    def run_hook(self, **environment):
        return subprocess.run([str(HERE / "hook.sh")], capture_output=True, text=True, check=True, env={
            "PATH": os.environ["PATH"], "HOME": str(self.home), "MUSE_LISTENER_HOME": str(self.home),
            "HATCH_HOOK_RUNTIME": str(self.home / "runtime.sh"), "HATCH_HOOK_DRY_RUN": "0",
            **environment}).stdout.strip()

    def test_starts_the_listener_silently(self):
        self.assertEqual(self.run_hook(), "SILENT {}")
        log, until = self.home / "listener.log", time.time() + 20
        while "\n" not in log.read_text() and time.time() < until:
            time.sleep(0.1)
        # The credential doesn't exist, so the real listener stops at its first step.
        self.assertIn(" stopped ", log.read_text())

    def test_silent_then_wakes_once(self):
        lock = self.store.lock()
        self.addCleanup(lock.close)
        self.assertEqual(self.run_hook(), "SILENT {}")
        self.store.add("MUSE-1.1.json", {"channel": "MUSE", "ts": "1.1", "thread_ts": "1.1"})
        self.assertTrue(self.run_hook(HATCH_HOOK_DRY_RUN="1").startswith("WAKE "))
        output = self.run_hook()
        self.assertEqual(json.loads(output.removeprefix("WAKE "))["messages"][0]["ts"], "1.1")
        self.assertEqual(self.run_hook(), "SILENT {}")


if __name__ == "__main__":
    unittest.main()
