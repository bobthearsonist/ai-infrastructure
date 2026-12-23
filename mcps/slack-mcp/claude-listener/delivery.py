"""Wake Claude sessions through the `claude` command, and tell the sender when that fails."""
import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from typing import NamedTuple

from routing import wake_text
from state import log

TIMEOUT = 60
RETRY_AFTER = (30, 2 * 60, 10 * 60)
SIGNED_OUT_PAUSE = 5 * 60
DAY = 24 * 3600
REMIND_AT_DAYS = (1, 5)

# What the command prints when trying again soon can't help.
KNOWN_FAILURES = (
    ("is archived and cannot accept new messages", "gone"),
    ("Session not found", "gone"),
    ("requires a trusted device", "refused"),
    ("trusted-device check", "old_sign_in"),  # signed in, but too long ago for this session
)
REASONS = {
    "gone": "its session has ended. A new session has to announce its address first.",
    "refused": "its session only accepts messages from a trusted device.",
    "retry": f"it could not be reached in {len(RETRY_AFTER) + 1} attempts. Send it again later.",
    "moved": "it closed or moved elsewhere before this reached it. If nothing answers here, send it again.",
}


class Outcome(NamedTuple):
    kind: str  # sent, gone, refused, signed_out, old_sign_in or retry
    detail: str = ""  # safe to log


class SignIn(NamedTuple):
    signed_in: bool
    expires: datetime | None


def run_claude(*arguments):
    return subprocess.run([os.environ.get("CLAUDE_BIN", "claude"), *arguments], stdin=subprocess.DEVNULL,
                          capture_output=True, encoding="utf-8", errors="replace", timeout=TIMEOUT,
                          cwd=os.environ.get("STATE_DIR"))


def send(session, text):
    """Post one message into a running session."""
    try:
        result = run_claude("-p", text, "--cloud", session)
    except subprocess.TimeoutExpired:
        detail = f"no answer in {TIMEOUT} seconds"
    except OSError as error:
        detail = f"could not start: {type(error).__name__}"
    else:
        if result.returncode == 0:
            return Outcome("sent")
        for words, kind in KNOWN_FAILURES:
            if words in result.stderr:
                return Outcome(kind, words)
        detail = f"exit code {result.returncode} {short_error(result.stderr)}"
    status = sign_in()
    return Outcome("signed_out" if status and not status.signed_in else "retry", detail)


def short_error(stderr):
    """The first error in a few plain words: no email addresses, links, IDs or tokens."""
    found = re.search(r"^Error: (?:failed to send message to cloud session \S+: )?(.*)", stderr, re.MULTILINE)
    words = re.findall(r"(?<!\S)[\w.,:;()'-]{1,24}(?!\S)", found[1] if found else "")
    return " ".join(words)[:100]


def sign_in():
    """The state of Claude's sign-in, or None if it can't be read.

    The command also prints the owner's email address and organization, so its output stays in here.
    """
    try:
        status = json.loads(run_claude("auth", "status").stdout)
        signed_in, expires = status["loggedIn"], status.get("loginExpiresAt")
    except (OSError, subprocess.SubprocessError, ValueError, LookupError, TypeError, AttributeError):
        return None
    if not isinstance(signed_in, bool):
        return None
    try:
        expires = datetime.fromisoformat(expires)
    except (TypeError, ValueError):
        return SignIn(signed_in, None)
    return SignIn(signed_in, expires if expires.tzinfo else expires.replace(tzinfo=timezone.utc))


class Worker:
    """Delivers what State has queued. `notify` and `owner_notice` must raise when they can't post."""

    def __init__(self, state, place, notify, owner_notice, send=send, sign_in=sign_in, now=time.time):
        self.state, self.place, self.notify, self.owner_notice = state, place, notify, owner_notice
        self.send, self.sign_in, self.now = send, sign_in, now
        self.paused_until, self.paused = 0, {}  # everything, and single inboxes

    def run_due(self):
        """Deliver what is due; returns when to run next, or None if nothing is waiting."""
        for delivery in self.state.due(self.now()):
            if self.now() < self.paused_until:
                break
            self.deliver(delivery)
        when = self.state.next_due()
        return None if when is None else max(when, self.paused_until)

    def deliver(self, delivery):
        message, inbox = delivery.message, delivery.inbox
        # Fails if the outcome couldn't be saved either; a full disk would otherwise repeat a wake forever.
        self.state.set("last_attempt", self.now())
        # Looked up now and not when queued, so a retry uses an address announced since.
        address = self.state.address(inbox)
        if not address or address.place != self.place:
            if self.state.place_at(inbox, message.ts) == self.place:
                # It was here when the message was posted, so the other copies left the message to this one.
                self.give_up(delivery, "moved")
            else:
                log("not here", inbox, message.channel, message.ts, address.place if address else "nowhere")
                # Not finished, because it woke nobody here and mustn't use up the thread's wakes.
                self.state.fail(delivery.id, "elsewhere")
            return
        if self.now() < self.paused.get(inbox, 0):
            self.state.wait_until(delivery.id, self.paused[inbox])
            return
        try:
            outcome = self.send(address.session, wake_text(message, inbox, delivery.last))
        except Exception as error:  # one bad message must not hold up the others
            outcome = Outcome("retry", type(error).__name__)
        log(outcome.kind, inbox, message.channel, message.ts, outcome.detail)
        if outcome.kind == "signed_out":
            self.paused_until = self.now() + SIGNED_OUT_PAUSE
            self.tell_signed_out()
            return
        if outcome.kind == "old_sign_in":
            # Only some sessions ask for a recent sign-in, so the others go on.
            self.paused[inbox] = self.now() + SIGNED_OUT_PAUSE
            self.state.wait_until(delivery.id, self.paused[inbox])
            if self.now() - (self.state.get("told old_sign_in") or 0) >= DAY:
                self.tell_once("old_sign_in", self.now(),
                               f"The session of {inbox} wants a newer Claude sign-in at {self.place}. Its "
                               f"messages are waiting and go out within {SIGNED_OUT_PAUSE // 60} minutes "
                               "after you sign in again there.")
            return
        if outcome.kind == "sent":
            self.state.finish(delivery.id)
        elif outcome.kind == "retry" and delivery.attempt < len(RETRY_AFTER):
            self.state.retry_at(delivery.id, self.now() + RETRY_AFTER[delivery.attempt])
        elif self.state.address(inbox) != address:
            # A new address was announced during this attempt.
            self.state.retry_at(delivery.id, self.now())
        else:
            self.give_up(delivery, outcome.kind)
        if outcome.kind != "retry":
            self.forget_told("signed_out")

    def give_up(self, delivery, kind):
        """Tell the sender, then close the delivery, so a crash in between can't lose the notice."""
        message, inbox = delivery.message, delivery.inbox
        if message.is_notice:
            # A notice about a notice could go on forever.
            log("notice not delivered", inbox, message.channel, message.ts, kind)
        else:
            try:
                self.notify(message, f"Not delivered to {inbox}: {REASONS[kind]}")
            except OSError as error:
                # Slack can't be reached either. Kept, so that the session or the sender hears of it later.
                log("could not tell the sender yet", inbox, message.channel, message.ts, type(error).__name__)
                self.state.retry_at(delivery.id, self.now() + RETRY_AFTER[-1])
                return
            except Exception as error:
                # Only the type: the message of a network error can contain private details.
                log("lost, and the sender could not be told", inbox, message.channel, message.ts, kind,
                    type(error).__name__)
        self.state.fail(delivery.id, kind)

    # The owner

    def check_sign_in(self):
        """Remind the owner before the sign-in ends. Looks at most once a day."""
        if self.now() - (self.state.get("sign_in_checked") or 0) < DAY:
            return
        self.state.set("sign_in_checked", self.now())
        status = self.sign_in()
        if not status:
            log("could not read the state of the sign-in")
            return
        if not status.signed_in:
            self.tell_signed_out()
            return
        self.forget_told("signed_out")
        if not status.expires:
            log("the sign-in has no readable end")
            return
        # Whole days, so that a daily look always comes before the day itself.
        days = (status.expires.timestamp() - self.now()) // DAY
        reached = [limit for limit in REMIND_AT_DAYS if days <= limit]
        if reached:
            end = status.expires.astimezone(timezone.utc).strftime("%d %B %Y, %H:%M UTC")
            self.tell_once("sign_in_ends", reached[0],
                           f"The Claude sign-in that wakes sessions at {self.place} ends on {end}. "
                           "Sign in again before then, or their messages will have to wait.")
        else:
            self.forget_told("sign_in_ends")

    def tell_signed_out(self):
        self.tell_once("signed_out", True,
                       f"Claude is signed out where sessions at {self.place} are woken. Their messages are "
                       f"waiting and go out within {SIGNED_OUT_PAUSE // 60} minutes after you sign in again.")

    def tell_once(self, key, value, text):
        if self.state.get(f"told {key}") == value:
            return
        try:
            self.owner_notice(text)
        except Exception as error:
            log("the owner could not be told", key, type(error).__name__)
        else:
            self.state.set(f"told {key}", value)

    def forget_told(self, key):
        if self.state.get(f"told {key}"):
            self.state.set(f"told {key}", None)
