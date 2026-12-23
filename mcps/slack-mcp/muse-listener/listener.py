"""Receive Slack messages over Socket Mode and save pointers to them for Muse's hook.

Runs on Muse's own machine, using an outbound connection only.

  listener.py start       start the listener in the background, if it isn't running
  listener.py done ID     mark a message as handled
  listener.py listen      receive messages in the foreground
"""
import fcntl
import json
import os
import pathlib
import re
import subprocess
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
MAX_FAILURES = 5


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
        """Process one envelope; returns False when Slack asks for a reconnect."""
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


def refresh_proxy():
    """Muse's proxy login changes while this process runs. A new shell gets the current one."""
    shell = subprocess.run(["bash", "-c", 'printf %s "${https_proxy:-$HTTPS_PROXY}"'],
                           capture_output=True, text=True, timeout=10)
    if shell.stdout:
        os.environ["HTTPS_PROXY"] = os.environ["https_proxy"] = shell.stdout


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
    """Handle messages until Slack asks for a reconnect."""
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


def only_instance(store):
    """An open file that holds the lock until this process ends, or None if another process has it."""
    lock = open(store.root / "lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        return None
    return lock


def listen(config, store):
    lock = only_instance(store)
    if not lock:
        sys.exit("already running")
    store.prune(time.time())
    listener, failures = Listener(config, store), 0
    # A restart gets a fresh environment, so stop after a few failures and let the hook ask for one.
    while failures < MAX_FAILURES:
        socket, started = None, time.time()
        try:
            refresh_proxy()
            socket = open_connection(credential(config["app_credential"]))
            log("connected")
            receive(socket, listener, store)
            log("reconnecting")
        except Exception as error:
            # Only the type: the message can contain the connection URL, which holds a ticket.
            detail = error.args[0] if type(error) is ConnectionError and error.args else ""
            log("disconnected", type(error).__name__, detail)
        finally:
            if socket:
                socket.close()
        failures = 0 if socket and time.time() - started > 60 else failures + 1
        time.sleep(min(5 * 2 ** failures, 60) if failures else 1)
    sys.exit("too many failures")


def start(store):
    lock = only_instance(store)
    if not lock:
        print("already running")
        return
    lock.close()
    begun = time.time()
    with open(HOME / "listener.log", "w", encoding="utf-8") as output:
        process = subprocess.Popen([sys.executable, __file__, "listen"], cwd=HOME, stdin=subprocess.DEVNULL,
                                   stdout=output, stderr=output, start_new_session=True)
    while time.time() - begun < 45 and process.poll() is None:
        if store.alive.exists() and store.alive.stat().st_mtime >= begun:
            print("running")
            return
        time.sleep(0.5)
    sys.exit("not connected yet:\n" + (HOME / "listener.log").read_text(encoding="utf-8")[-1000:])


def main():
    command, *arguments = sys.argv[1:] or [""]
    store = Store(HOME / "state")
    if command == "start":
        start(store)
    elif command == "done" and len(arguments) == 1:
        print("done" if store.finish(arguments[0]) else "no such open message")
    elif command == "listen":
        listen(json.loads((HOME / "config.json").read_text(encoding="utf-8")), store)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
