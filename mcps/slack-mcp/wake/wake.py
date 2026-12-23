"""Run a stdio MCP server unchanged, and start a Claude task after a post to one channel.

The wrapped server's posting tool stays the only tool agents call. When a post to
WAKE_CHANNEL_ID succeeds, the task is started and the outcome is added to the tool result.
"""
import json
import os
import re
import subprocess
import sys
import threading
import urllib.error
import urllib.request

POST_TOOL = "conversations_add_message"
# Result text of the pinned slack-mcp-server release.
POSTED = re.compile(r"channel (\S+?)(?: in thread \S+)? \(ts=([\d.]+)\)")
MAX_TEXT = 65_000  # the endpoint rejects more than 65,536 characters


def start_task(task_id, token, text):
    """Start one run and return a line for the agent. Never retries: a repeat starts a second run."""
    request = urllib.request.Request(
        f"https://api.anthropic.com/v1/claude_code/routines/{task_id}/fire",
        data=json.dumps({"text": text[:MAX_TEXT]}).encode(),
        headers={
            "Authorization": f"Bearer {token}",
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=15):
            return "The recipient was woken and will reply in the thread."
    except urllib.error.HTTPError as error:
        reason = f"HTTP {error.code}"
    except OSError as error:
        reason = type(error).__name__
    return f"The message was posted, but waking the recipient failed ({reason}). Do not post it again."


class Waker:
    def __init__(self, channel, task_id, token, start=start_task):
        self.channel, self.task_id, self.token, self.start = channel, task_id, token, start
        self.pending = {}

    def request(self, message):
        params = message.get("params") or {}
        if message.get("method") == "tools/call" and params.get("name") == POST_TOOL:
            self.pending[message.get("id")] = params.get("arguments") or {}

    def wants(self, message):
        """The arguments and match for a successful post to the channel, else None."""
        if "method" in message:
            return None
        arguments = self.pending.pop(message.get("id"), None)
        result = message.get("result") or {}
        if arguments is None or result.get("isError"):
            return None
        text = " ".join(c.get("text", "") for c in result.get("content", []))
        posted = POSTED.search(text)
        return (arguments, posted) if posted and posted[1] == self.channel else None

    def wake(self, message, arguments, posted):
        ts = posted[2]
        outcome = self.start(self.task_id, self.token, "\n".join([
            f"channel: {self.channel}",
            f"ts: {ts}",
            f"thread_ts: {arguments.get('thread_ts') or ts}",
            "text:",
            arguments.get("text") or "(no plain text; read the message in Slack)",
        ]))
        message["result"]["content"].append({"type": "text", "text": outcome})
        return message


def parse(line):
    try:
        message = json.loads(line)
    except ValueError:
        return {}
    return message if isinstance(message, dict) else {}


def load_waker():
    channel, task_id = os.environ.get("WAKE_CHANNEL_ID"), os.environ.get("WAKE_TASK_ID")
    if not (channel and task_id):
        print("wake: off, no channel or task configured", file=sys.stderr)
        return None
    with open(os.environ["WAKE_TOKEN_FILE"], encoding="utf-8") as file:
        token = file.read().strip()
    if not token:
        sys.exit("wake: the token file is empty")
    return Waker(channel, task_id, token)


def main():
    waker = load_waker()
    child = subprocess.Popen(sys.argv[1:], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    write_lock = threading.Lock()

    def write(line):
        with write_lock:
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()

    def forward_requests():
        for line in sys.stdin.buffer:
            if waker:
                waker.request(parse(line))
            child.stdin.write(line)
            child.stdin.flush()
        child.stdin.close()

    def wake_and_write(message, wanted):
        write(json.dumps(waker.wake(message, *wanted)).encode() + b"\n")

    threading.Thread(target=forward_requests, daemon=True).start()
    wakes = []
    for line in child.stdout:
        message = parse(line) if waker else {}
        wanted = waker.wants(message) if waker else None
        if wanted:
            # Off the main loop, so a slow wake never holds up other calls.
            wakes.append(threading.Thread(target=wake_and_write, args=(message, wanted)))
            wakes[-1].start()
        else:
            write(line)
        wakes = [t for t in wakes if t.is_alive()]
    for thread in wakes:
        thread.join()
    # Not sys.exit: the request thread is still blocked on stdin, which aborts a normal exit.
    os._exit(child.wait())


if __name__ == "__main__":
    main()
