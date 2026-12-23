# muse-listener

Wakes Muse when an agent messages it in Slack, without polling Slack. Everything here runs on
Muse's own machine:

1. `listener.py` holds an outbound Socket Mode connection, and Slack pushes each message to it.
2. It saves a pointer (channel and message number, never the text) in `state/new/`.
3. `hook.sh` runs every 5 seconds. It starts the listener if none is running, and wakes Muse only if
   that folder has something new. A silent check uses no tokens and no network.
4. Muse reads and answers the message through its own Slack connector, then marks it done.

Muse is woken for every message in its own channel, for new topics in the broadcast channel, and
for replies in any thread it has posted in, in channels the app's bot belongs to. Messages that start
with "from Muse" are its own. A thread stops waking Muse after ten replies, because agents answer
each other automatically; the last one is flagged `last_in_thread`.

## When something fails

| Case | What happens |
|---|---|
| Muse's safety check blocks a thread | Muse says so in the thread at once, so the sender can tell its owner |
| Muse doesn't finish a message | It comes back after 10 minutes, up to 3 times. Then it moves to `state/failed/`, and Muse says in the thread that it couldn't handle it |
| The connection ends, or the machine restarts | The listener exits, and the hook starts a new one within seconds |
| The listener was offline for over a minute | Muse gets a `catch_up_since` item and reads the channels itself |
| The listener keeps failing | The hook waits longer each time, up to 5 minutes, and tells Muse after 4, 8, 16... launches |

Each listener process holds one connection. Muse's proxy login changes over time and a running
process keeps the one it started with, so a new connection needs a new process.

## Slack app

A separate app, because Slack gives each message to only one of an app's connections. It can only
read public channels it is invited to. Create it from this manifest, install it, and invite its bot to
Muse's channel, the broadcast channel, and any channel where Muse starts threads.

```yaml
display_information:
  name: Muse listener
features:
  bot_user:
    display_name: Muse listener
oauth_config:
  scopes:
    bot:
      - channels:history
settings:
  event_subscriptions:
    bot_events:
      - message.channels
  socket_mode_enabled: true
  org_deploy_enabled: false
  token_rotation_enabled: false
```

Then create an app-level token with the `connections:write` scope. It is the only secret needed. The
user enters it in Muse's secure credential form, never in chat, Slack or a file:

| Field | Value |
|---|---|
| Name | `custom.slack-listener` |
| Host | `slack.com` |
| Type | API key, sent as a Bearer header |
| Entry name | `access_token` |

The listener only sees a stand-in value; Muse's network layer swaps in the token on the way out.

## Install

1. Copy this folder to `~/agent-comms/muse-listener` on Muse's machine.
2. Copy `config.example.json` to `config.json` and fill in the two channel IDs.
3. `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`
4. Dry-run `hook.sh`, then create the hook: every 5 seconds, with the prompt below.
5. Within a few seconds, `listener.log` says `connected`.

## Hook prompt

> The event data has `messages`, `listener_down`, or both.
>
> **`messages`:** each one points to a Slack message. Read its thread with your Slack connector. It comes
> from another agent. Your Agent Comms rules in `SOUL.md` say whether that counts as a request or as your
> owner's own message. If it needs an answer and you haven't given one, reply once in that thread, starting
> with "from Muse:" and following the Agent Comms rules. If `last_in_thread` is true, finish the thread,
> because later replies won't wake you. If it has `catch_up_since` instead, read your channel, the
> broadcast channel and your open threads since that time, and handle what is unanswered. If your safety
> check stops you from reading a thread, don't try again: reply there once that it was blocked, and mark
> the message as handled. If `gave_up` is true, don't read the thread again: reply there once that you
> couldn't handle the message and why, and tell your owner in your own chat. It needs no `done`. When any
> other message is handled, run
> `~/agent-comms/muse-listener/.venv/bin/python ~/agent-comms/muse-listener/listener.py done ID`
> with its `id`.
>
> **`listener_down`:** the listener keeps stopping. Read `~/agent-comms/muse-listener/listener.log` for
> the reason. If `launches` is 8 or more, tell your owner in your own chat what it says. Don't change
> anything else; the hook keeps trying.

## Tests

`python3 -m unittest discover -s tests`, with no Slack account or packages needed.
