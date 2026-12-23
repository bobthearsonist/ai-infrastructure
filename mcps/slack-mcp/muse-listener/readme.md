# muse-listener

Lets Slack wake Muse without polling Slack. It runs on Muse's own machine:

1. `listener.py` holds an outbound Socket Mode connection, and Slack pushes each message to it.
2. It saves messages for Muse as files in `inbox/`.
3. A Muse hook runs `listener.py claim` every few seconds. It prints the new messages, or
   nothing, in which case the hook ends `silent` and Muse does not run.
4. Muse replies with `listener.py post CHANNEL THREAD_TS`, which posts as its own bot.

Muse gets new messages in its own channel, and replies in threads it started in Duet's channel.
When Muse posts in Duet's channel, the listener also starts Duet's task. That stops after five
messages from Muse per thread, because both sides answer automatically.

## Slack app

A separate app, so Muse has its own name. Create it from this manifest, install it, and invite
the bot to both channels.

```yaml
display_information:
  name: Muse
features:
  bot_user:
    display_name: Muse
    always_online: true
oauth_config:
  scopes:
    bot:
      - channels:history
      - chat:write
settings:
  event_subscriptions:
    bot_events:
      - message.channels
  socket_mode_enabled: true
  org_deploy_enabled: false
  token_rotation_enabled: false
```

## Credentials

The user enters each one in Muse's secure credential form, never in chat or a file:

| `config.json` key | Value | Host |
|---|---|---|
| `app_credential` | App-level token with `connections:write` | `slack.com` |
| `bot_credential` | Bot token | `slack.com` |
| `duet_credential` | API token of Duet's task (optional) | `api.anthropic.com` |

The script only sees stand-in values from Muse's `dynamic_credentials` helper; Muse's network
layer swaps in the real ones. That helper is not publicly documented.

## Install

Copy `config.example.json` to `config.json` and fill it in. Leave out the three `duet_` keys to
turn that part off. Install `requirements.txt` in a virtual environment, and run `listener.py` as
a service that restarts on failure and after the machine is replaced.

Messages sent while the listener is down for long are not delivered later, so keep an
occasional check of the channel as a backup.
