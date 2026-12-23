"""Receive Slack messages over Socket Mode and save pointers to them for Muse's hook.

Runs on Muse's own machine, using an outbound connection only.

  listener.py listen      receive messages until the connection ends; the hook starts this
  listener.py done ID     mark a message as handled
"""
import json
import os
import pathlib
import re
import sys
import time
import urllib.request
from urllib.parse import urlparse

from store import MAX_WAKES_PER_THREAD, Store

HOME = pathlib.Path(__file__).resolve().parent
CREDENTIAL_HELPER = "/opt/muse/skills/custom-connector-setup/bin"
# Everything else with a subtype is an edit, delete, join or other housekeeping event.
MESSAGE_SUBTYPES = {None, "bot_message", "file_share", "thread_broadcast"}
FROM_MUSE = re.compile(r"[\s*_>]*from muse\b", re.IGNORECASE)
CHANNEL, TS = re.compile(r"[A-Z0-9]+"), re.compile(r"\d+\.\d+")
# Slack resends an unacknowledged message within a minute; anything longer may be lost.
RESENT_WITHIN = 60


def log(*parts):
    print(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), *parts, file=sys.stderr, flush=True)


def credential(name):
    """A stand-in value; Muse's network layer swaps in the real token on the way out."""
    sys.path.insert(0, CREDENTIAL_HELPER)
    from dynamic_credentials import dynamic_credential_entry
    return dynamic_credential_entry(name)["surrogate"]


class Listener:
    def __init__(self, config, store):
        self.inbox, self.broadcast, self.store = config["muse_channel"], config.get("broadcast_channel"), store

    def handle(self, envelope, acknowledge):
        """Process one envelope; returns False when Slack is about to close the connection."""
        if envelope.get("type") == "disconnect":
            return False
        if envelope.get("type") == "events_api":
            self.route((envelope.get("payload") or {}).get("event") or {})
            # Acknowledged only once saved, so a crash before this makes Slack resend.
            acknowledge(envelope["envelope_id"])
        return True

    def route(self, event):
        channel, ts = event.get("channel") or "", event.get("ts") or ""
        parent = event.get("thread_ts") or ts
        if (event.get("type") != "message" or event.get("subtype") not in MESSAGE_SUBTYPES
                or not CHANNEL.fullmatch(channel) or not TS.fullmatch(ts) or not TS.fullmatch(parent)):
            return
        thread, reply = f"{channel}-{parent}", parent != ts
        if FROM_MUSE.match(event.get("text") or ""):
            self.store.join(thread)
            return
        for_muse = (channel == self.inbox or (channel == self.broadcast and not reply)
                    or (reply and self.store.joined(thread)))
        if not for_muse:
            return
        item = {"channel": channel, "ts": ts, "thread_ts": parent}
        if reply:
            count = self.store.wakes(thread) + 1
            if count > MAX_WAKES_PER_THREAD:
                log("thread limit reached", thread)
                return
            item["last_in_thread"] = count == MAX_WAKES_PER_THREAD
        if not self.store.add(f"{channel}-{ts}.json", item):
            log("duplicate", ts)
            return
        log("saved", ts)
        if reply:
            self.store.count_wake(thread, ts)


def open_connection(token):
    import websocket
    request = urllib.request.Request("https://slack.com/api/apps.connections.open", data=b"", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(request, timeout=20) as response:
        reply = json.loads(response.read())
    if not reply.get("ok"):
        raise ConnectionError(reply.get("error"))
    options = {}
    proxy = urlparse(os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or "")
    if proxy.hostname:
        options = {"http_proxy_host": proxy.hostname, "http_proxy_port": proxy.port, "proxy_type": "http"}
        if proxy.username:
            options["http_proxy_auth"] = (proxy.username, proxy.password or "")
    # Slack pings every few seconds, so a silent minute means a dead connection.
    return websocket.create_connection(reply["url"], timeout=60, **options)


def receive(socket, listener, store, now=time.time):
    """Handle messages until Slack closes the connection."""
    from websocket import ABNF

    def acknowledge(envelope_id):
        socket.send(json.dumps({"envelope_id": envelope_id}))

    offline = store.silent_for(now())
    if offline is not None and offline > RESENT_WITHIN:
        since = int(now() - offline)
        store.add(f"catch-up-{since}.json", {"catch_up_since": since})
    while True:
        store.alive.touch()
        opcode, frame = socket.recv_data_frame(control_frame=True)
        if opcode == ABNF.OPCODE_CLOSE:
            return
        if opcode == ABNF.OPCODE_TEXT and not listener.handle(json.loads(frame.data), acknowledge):
            return


def listen(config, store):
    """Hold one connection, then exit.

    Muse's proxy login changes over time and a running process keeps the one it started with,
    so every connection gets a new process.
    """
    lock = store.lock()
    if not lock:
        sys.exit("already running")
    store.prune(time.time())
    socket = None
    try:
        socket = open_connection(credential(config["app_credential"]))
        log("connected")
        receive(socket, Listener(config, store), store)
        log("closed by Slack")
    except Exception as error:
        # Only the type: the message can contain the connection URL, which holds a ticket.
        detail = error.args[0] if type(error) is ConnectionError and error.args else ""
        log("stopped", type(error).__name__, detail)
    finally:
        if socket:
            socket.close()


def main():
    command, *arguments = sys.argv[1:] or [""]
    store = Store(HOME / "state")
    if command == "done" and len(arguments) == 1:
        print("done" if store.finish(arguments[0]) else "no such open message")
    elif command == "listen":
        listen(json.loads((HOME / "config.json").read_text(encoding="utf-8")), store)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
