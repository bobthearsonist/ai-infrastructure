import io
import json
import os
import pathlib
import subprocess
import sys
import unittest
import urllib.error
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import wake  # noqa: E402


def call(arguments, tool=wake.POST_TOOL, id=1):
    return {"id": id, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}


def result(text, id=1, error=False):
    return {"id": id, "result": {"content": [{"type": "text", "text": text}], "isError": error}}


class WakerTest(unittest.TestCase):
    def setUp(self):
        self.started = []
        self.waker = wake.Waker("C1", "trig", "tok", lambda *a: self.started.append(a) or "woken")

    def run_post(self, arguments, text, **kwargs):
        self.waker.request(call(arguments))
        message = result(text, **kwargs)
        wanted = self.waker.wants(message)
        return self.waker.wake(message, *wanted) if wanted else None

    def test_wakes_for_a_new_message(self):
        reply = self.run_post({"channel_id": "#inbox", "text": "hi"},
                              "Successfully posted message to channel C1 (ts=10.5)")
        self.assertEqual(self.started, [("trig", "tok", "channel: C1\nts: 10.5\nthread_ts: 10.5\ntext:\nhi")])
        self.assertEqual(reply["result"]["content"][-1]["text"], "woken")

    def test_keeps_the_thread_for_a_reply(self):
        self.run_post({"channel_id": "C1", "thread_ts": "9.1", "text": "hi"},
                      "Successfully posted message to channel C1 in thread 9.1 (ts=10.5)")
        self.assertIn("ts: 10.5\nthread_ts: 9.1\n", self.started[0][2])

    def test_ignores_other_channels_failures_and_tools(self):
        self.assertIsNone(self.run_post({}, "Successfully posted message to channel C2 (ts=1.1)"))
        self.assertIsNone(self.run_post({}, "posted to channel C1 (ts=1.1)", error=True))
        self.waker.request(call({}, tool="conversations_history"))
        self.assertIsNone(self.waker.wants(result("message to channel C1 (ts=1.1)")))
        self.assertEqual(self.started, [])

    def test_reports_a_failed_start_without_the_token(self):
        error = urllib.error.HTTPError("u", 429, "slow down", {}, io.BytesIO())
        with mock.patch("urllib.request.urlopen", side_effect=error) as urlopen:
            outcome = wake.start_task("trig", "tok", "x")
        self.assertIn("HTTP 429", outcome)
        self.assertNotIn("tok", outcome)
        self.assertEqual(urlopen.call_count, 1)

    def test_sends_the_documented_request(self):
        with mock.patch("urllib.request.urlopen") as urlopen:
            wake.start_task("trig", "tok", "x" * 70_000)
        request = urlopen.call_args[0][0]
        self.assertEqual(request.full_url, "https://api.anthropic.com/v1/claude_code/routines/trig/fire")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), "Bearer tok")
        self.assertEqual(len(json.loads(request.data)["text"]), wake.MAX_TEXT)

    def test_passes_everything_through_when_off(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("WAKE_")}
        lines = b'{"id":1,"method":"ping"}\nnot json\n'
        done = subprocess.run([sys.executable, str(HERE.parent / "wake.py"), "cat"],
                              input=lines, capture_output=True, env=env, timeout=20)
        self.assertEqual((done.stdout, done.returncode), (lines, 0))

    def test_exits_with_the_server_while_stdin_is_open(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("WAKE_")}
        with subprocess.Popen([sys.executable, str(HERE.parent / "wake.py"), "sh", "-c", "exit 3"],
                              stdin=subprocess.PIPE, stderr=subprocess.PIPE, env=env) as process:
            self.assertEqual(process.wait(timeout=20), 3)
            self.assertNotIn(b"Fatal", process.stderr.read())


if __name__ == "__main__":
    unittest.main()
