"""Receive Slack messages over Socket Mode and save them for Muse's hook.

Runs on Muse's own machine, using an outbound connection only.

  listener.py                             receive messages (the service)
  listener.py claim                       print new messages as JSON, or nothing (the hook)
  listener.py post CHANNEL [THREAD_TS]    post stdin as Muse's bot
"""
import json
import os
import pathlib
import re
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

HOME = pathlib.Path(__file__).resolve().parent
CREDENTIAL_HELPER = "/opt/muse/skills/custom-connector-setup/bin"
# Everything else with a subtype is an edit, delete, join or other housekeeping event.
MESSAGE_SUBTYPES = {None, "bot_message", "file_share", "thread_broadcast"}
FROM_MUSE = re.compile(r"[\s*_]*from muse\b", re.IGNORECASE)
TS = re.compile(r"\d+\.\d+")
# Muse and Duet both answer automatically, so an unlimited thread could run forever.
MAX_WAKES_PER_THREAD = 5


def log(*parts):
    print(*parts, file=sys.stderr, flush=True)


def credential(name):
    """A stand-in value; Muse's network layer swaps in the real token on the way out."""
    sys.path.insert(0, CREDENTIAL_HELPER)
    from dynamic_credentials import dynamic_credential_entry
    return dynamic_credential_entry(name)["surrogate"]


def post_json(url, token, body, headers=None):
    request = urllib.request.Request(url, data=json.dumps(body).encode(), headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json", **(headers or {}),
    })
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read() or b"{}")


class Inbox:
    """One file per message: inbox/ until the hook claims it, then claimed/."""

    def __init__(self, root):
        self.new, self.claimed = pathlib.Path(root, "inbox"), pathlib.Path(root, "claimed")
        for folder in (self.new, self.claimed):
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)

    def add(self, event):
        """Save a message; False if it was seen before."""
        name = f"{event['channel']}-{event['ts']}.json"
        if (self.new / name).exists() or (self.claimed / name).exists():
            return False
        partial = self.new / f".{name}"
        with open(partial, "w", encoding="utf-8") as file:
            json.dump({key: event.get(key) for key in ("channel", "ts", "thread_ts", "text")}, file)
            file.flush()
            os.fsync(file.fileno())
        partial.rename(self.new / name)
        return True

    def claim(self):
        messages = []
        for path in sorted(self.new.glob("[!.]*.json"), key=lambda p: p.stat().st_mtime_ns):
            messages.append(json.loads(path.read_text(encoding="utf-8")))
            path.rename(self.claimed / path.name)
        return messages


class Threads:
    """Muse's threads in Duet's channel: one file each, listing the messages that woke Duet."""

    def __init__(self, root):
        self.folder = pathlib.Path(root, "threads")
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)

    def has(self, thread_ts):
        return bool(TS.fullmatch(thread_ts or "")) and (self.folder / thread_ts).exists()

    def record(self, thread_ts, ts):
        """Record a message; False if it was seen before or the thread is at its limit."""
        path = self.folder / thread_ts
        seen = path.read_text(encoding="utf-8").split() if path.exists() else []
        if ts in seen:
            return False
        if len(seen) >= MAX_WAKES_PER_THREAD:
            log("thread limit reached", thread_ts)
            return False
        with open(path, "a", encoding="utf-8") as file:
            file.write(ts + "\n")
        return True


class Listener:
    def __init__(self, config, inbox, threads, wake_duet=None):
        self.config, self.inbox, self.threads, self.wake_duet = config, inbox, threads, wake_duet

    def handle(self, envelope, acknowledge):
        """Process one envelope; returns False when Slack asks for a reconnect."""
        if envelope.get("type") == "disconnect":
            return False
        if envelope.get("type") == "events_api":
            event = (envelope.get("payload") or {}).get("event") or {}
            wake = self.route(event)
            # Acknowledged only once saved, so a crash before this makes Slack resend.
            acknowledge(envelope["envelope_id"])
            if wake:
                self.wake_duet(event)
        return True

    def route(self, event):
        """Save messages for Muse; returns True if Duet should be woken."""
        if (event.get("type") != "message" or event.get("subtype") not in MESSAGE_SUBTYPES
                or not TS.fullmatch(event.get("ts") or "")):
            return False
        channel, from_muse = event.get("channel"), bool(FROM_MUSE.match(event.get("text") or ""))
        if channel == self.config["muse_channel"] and not from_muse:
            log("saved" if self.inbox.add(event) else "duplicate", event["ts"])
        elif channel == self.config.get("duet_channel"):
            thread = event.get("thread_ts") or event["ts"]
            if from_muse and TS.fullmatch(thread):
                # Other senders wake Duet themselves.
                return self.threads.record(thread, event["ts"]) and self.wake_duet is not None
            if self.threads.has(thread):
                log("saved" if self.inbox.add(event) else "duplicate", event["ts"])
        return False


def duet_waker(task_id, credential_name):
    def wake(event):
        text = (f"channel: {event['channel']}\nts: {event['ts']}\n"
                f"thread_ts: {event.get('thread_ts') or event['ts']}\ntext:\n{event.get('text') or ''}")
        try:
            post_json(f"https://api.anthropic.com/v1/claude_code/routines/{task_id}/fire",
                      credential(credential_name), {"text": text[:65_000]},
                      {"anthropic-version": "2023-06-01"})
            log("woke Duet", event["ts"])
        except urllib.error.HTTPError as error:
            log("waking Duet failed", event["ts"], "HTTP", error.code)
        except Exception as error:
            log("waking Duet failed", event["ts"], type(error).__name__)
    return wake


def post(token, channel, thread_ts, text):
    if not FROM_MUSE.match(text):
        text = f"from Muse: {text}"
    body = {"channel": channel, "text": text}
    if thread_ts:
        body["thread_ts"] = thread_ts
    reply = post_json("https://slack.com/api/chat.postMessage", token, body)
    if not reply.get("ok"):
        sys.exit(f"Slack refused the post: {reply.get('error')}")
    return reply["ts"]


def connect(token):
    import websocket
    reply = post_json("https://slack.com/api/apps.connections.open", token, {})
    if not reply.get("ok"):
        raise ConnectionError(f"Slack refused: {reply.get('error')}")
    options = {}
    proxy = urlparse(os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or "")
    if proxy.hostname:
        options = {"http_proxy_host": proxy.hostname, "http_proxy_port": proxy.port, "proxy_type": "http"}
        if proxy.username:
            options["http_proxy_auth"] = (proxy.username, proxy.password or "")
    # Slack pings about every 10 seconds, so a silent minute means a dead connection.
    return websocket.create_connection(reply["url"], timeout=60, **options)


def main():
    config = json.loads((HOME / "config.json").read_text(encoding="utf-8"))
    inbox = Inbox(HOME)
    command, *arguments = sys.argv[1:] or ["listen"]
    if command == "post":
        channel, thread_ts = arguments[0], (arguments[1] if len(arguments) > 1 else None)
        if channel not in (config["muse_channel"], config.get("duet_channel")):
            sys.exit("post: only the configured channels are allowed")
        print(post(credential(config["bot_credential"]), channel, thread_ts, sys.stdin.read().strip()))
        return
    if command == "claim":
        messages = inbox.claim()
        if messages:
            print(json.dumps(messages))
        return
    if command != "listen":
        sys.exit(f"unknown command: {command}")

    wake = None
    if config.get("duet_task_id"):
        wake = duet_waker(config["duet_task_id"], config["duet_credential"])
    listener = Listener(config, inbox, Threads(HOME), wake)
    delay = 1
    while True:
        socket = None
        try:
            socket = connect(credential(config["app_credential"]))
            log("connected")
            delay = 1
            while listener.handle(json.loads(socket.recv() or "{}") or {"type": "disconnect"},
                                  lambda id: socket.send(json.dumps({"envelope_id": id}))):
                pass
        except Exception as error:
            # Only the type: messages can contain the connection URL, which holds a ticket.
            log("disconnected", type(error).__name__)
            delay = min(delay * 2, 60)
        finally:
            if socket:
                socket.close()
        time.sleep(delay)


if __name__ == "__main__":
    main()
