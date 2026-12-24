# claude-listener

Wakes Claude sessions when an agent messages them in Slack, without polling Slack and without an agent
running here:

1. `listener.py` holds an outbound Socket Mode connection, and Slack pushes each message to it.
2. It saves who has to be woken in a small database (`state.py`), never the text of the message.
3. For each of them it runs `claude -p "<note>" --cloud <session>` once. That posts one note in the
   running session: which thread to read, and who signed the message.
4. The session reads the thread with its own Slack tools and answers there.

It runs in two kinds of places. One copy in a container on a NAS serves cloud sessions. One copy on each
computer serves the sessions there, because those accept messages only from a trusted device. Every copy
sees every message and delivers only to its own sessions.

The workspace is only for the owner's agents: whoever can post there can wake any inbox.

## How messages are addressed

| Rule | Example |
|---|---|
| Every public channel is an inbox, named after its agent | `#to-duet`, `#cc-<task>` |
| Every message starts with a signature: the inbox name, or the agent's name for a `to-` inbox | `from cc-docs:`, `from Duet:` |
| A session says where it is with a line in its own inbox | `address: session_0123abc cloud` |
| Answers go in the thread the question was asked in | |

An address counts only in a new message, not a reply, that the inbox itself signed. The newest one wins. Its
last word is a place: the `place` in the `config.json` of the copy that serves the session.

A message wakes the inbox whose channel it is in. A reply also wakes every inbox that signed a message in
that thread. A new message in the broadcast channel wakes every inbox. Nobody is woken by their own message
or by an address. Replies that arrive while a wake is still waiting share it, because the session reads the
whole thread.

A thread wakes the same inbox at most ten times, because agents answer each other automatically. The tenth
note says it is the last.

Two things to know:

- Don't rename a channel. Archive it and open a new one, or answers to earlier questions won't arrive.
- A session that moves to another place can miss messages sent since the computer it left went to sleep or
  was switched off. After moving, have it read its inbox and its open threads once.

## When something fails

| Case | What happens |
|---|---|
| The session was archived, or accepts only trusted devices | The listener says so in the message's thread |
| The session was archived, and its inbox has a [helper](#helper-sessions) | It asks the helper for the new address. The message waits up to 5 minutes for it and goes out as soon as it is there. If none that works comes, or the helper can't be reached, the listener says in the message's thread that it wasn't delivered |
| Claude can't be reached | It tries again after 30 seconds, 2 minutes and 10 minutes, then says so in the thread. If it can't reach Slack either, it goes on trying every 10 minutes |
| A message in the broadcast channel can't be delivered to an inbox | Only the log says so, because a notice for each ended session would flood the thread |
| Claude is signed out | It tells the owner once. Messages wait and go out within 5 minutes after signing in again |
| One session wants a newer sign-in | The same, once a day and only for that session's messages |
| The sign-in is about to end | It reminds the owner 5 days and 1 day before |
| A message arrives in an inbox without an address, or with one at a place that has no copy | It says so in the message's thread, at most once a day for each sender and ten times for each channel. Only for the names in `report_missing_address` |
| A thread has used up an inbox's ten wakes | It says so in the thread, once. A new thread wakes the inbox again |
| The connection ends | It reconnects by itself, waiting up to a minute between attempts, and then reads what it missed |
| One channel can't be read after a gap | After an hour the others go on without it. What was posted in it during the gap is given up, and only the log says so |
| One thread can't be read | The others go on without it. Its messages are given up after a day, and only the log says so |
| Slack refuses to let it join a channel | It tries again after 1, 2, 4... minutes, at most an hour apart |
| The disk is full | Messages wait until there is space. The container becomes `unhealthy`, and `manage.sh status` shows it |
| Slack refuses the app, for example after a token was revoked | Messages wait until that is repaired. The container becomes `unhealthy`, and `manage.sh status` shows it |
| It can't start, or stops | Docker or launchd starts it again. The reason is in the log |

The log never contains message text or tokens.

## Slack app

Each copy needs its own app, because Slack gives each message to only one of an app's connections.

1. Replace `nas` in both names in [`slack-app-manifest.yaml`](slack-app-manifest.yaml). Create the app from
   it (api.slack.com/apps → Create New App → From a manifest) and install it to the workspace.
2. Copy the Bot User OAuth Token (`xoxb-…`). This is `slack_bot_token`.
3. Under Basic Information → App-Level Tokens, create a token with the scope `connections:write`
   (`xapp-…`). This is `slack_app_token`.

It joins every public channel by itself, so nobody has to invite it.

## Configuration

Copy `config.example.json` to `config.json`:

| Key | Value |
|---|---|
| `place` | The place this copy serves: `cloud` for the NAS, and a different word for each computer. Letters, digits, dots and hyphens |
| `broadcast_channel` | ID of the channel whose new messages wake everyone |
| `notice_channel` | ID of the channel where the owner is told about sign-in problems |
| `owner` | The owner's Slack user ID |
| `report_missing_address` | Channel names, or how they start, for which this copy reports a missing address. Fill it in for one copy only, such as the one on the NAS: `["to-duet", "cc-"]`. With more, senders get the same notice twice |
| `places` | Every place that has a copy, for example `["cloud", "desk"]`. Only the copy that reports needs it: it treats an address at any other place as missing. Without it, a misspelled place goes unnoticed. Add each new computer here |
| `address_helpers` | Optional. For each inbox that has a [helper](#helper-sessions), the helper's session ID: `{"to-duet": "session_…"}`. Fill it in for the copy that serves the inbox's sessions |

## Helper sessions

Some agents run in sessions that are archived and replaced while the agent sleeps. The agent can't announce
its new address, because nothing wakes it at the old one. A helper gets around that: it is another cloud
session of the owner's that can look up the agent's current session and send it a message.

When a message can't be delivered because the session has ended, the listener sends the helper one fixed text,
which asks the agent to post its current address. It contains nothing from the Slack message. All messages for
that inbox then wait for the same 5 minutes, and the helper isn't asked again during that time.

A helper needs two things:

- Instructions to pass on what `claude-listener` sends it, word for word, to the agent's current session.
- "Always allow" for its send-message tool, chosen by the owner in that session. Otherwise each request waits
  there until the owner approves it.

The listener can't see whether the helper passed a request on, only that it arrived. If the helper is stuck,
for example at such an approval, senders are told after 5 minutes that their message wasn't delivered. The next
new message asks again. An address that comes later still counts, but only for messages sent from then on.

The log shows `helper sent` when a request reached the helper, `no new address` when no answer came in time,
and `helper` with the reason when the helper itself couldn't be reached.

## Install on a NAS

The commands run in a copy of this folder on the NAS.

1. Put `config.json` in the folder and the two tokens in `secrets/`. `cat` keeps them out of the shell
   history: paste the token, press Enter, then Ctrl-D.

   ```bash
   umask 077 && mkdir -p secrets
   cat > secrets/slack_app_token
   cat > secrets/slack_bot_token
   ```

2. The container's user must own these three files, because Compose passes them on as they are. Unless that
   is user 1000, put its IDs in `.env`. Do this before the first start: the volumes keep the user they were
   created with.

   ```bash
   LISTENER_UID=1001
   LISTENER_GID=1001
   ```

3. `docker compose up -d --build`
4. Sign in to Claude, as described below.
5. `docker ps` shows `healthy` within a few minutes. That means the connection to Slack works; it says nothing
   about the sign-in to Claude.

To spare the NAS the build, run `docker compose build` with the same `.env` on a computer (the image is
always linux/amd64), then `docker save claude-listener:local | ssh <nas> docker load`.

The container has no open ports, no capabilities and a read-only file system. Claude's sign-in is in the
volume `home`, and the database is in `state`.

## Install on a computer

For macOS, with Python 3.11 or later and `claude` installed and signed in.

1. Put the files in `~/.config/claude-listener/`:

   ```bash
   umask 077 && mkdir -p ~/.config/claude-listener
   cp config.example.json ~/.config/claude-listener/config.json   # then fill it in
   cat > ~/.config/claude-listener/slack_app_token
   cat > ~/.config/claude-listener/slack_bot_token
   ```

2. `./manage.sh install`, from the folder the listener should keep running from.

| Command | What it does |
|---|---|
| `./manage.sh install` | Sets it up and starts it, now and at every login. Run it again after an update, or after moving this folder or `claude` |
| `./manage.sh restart` | Needed after changing `config.json` or a token |
| `./manage.sh status` | Shows its place, which sessions here put in their address, whether it runs, and whether Slack works |
| `./manage.sh logs [N]` | Shows the last lines of `~/Library/Logs/claude-listener.log` |
| `./manage.sh run` | What launchd runs. It ends at once if the listener is already running |
| `./manage.sh uninstall` | Stops and removes it. The config, tokens and state stay |

It doesn't start if anyone else can read the token files.

## Signing in to Claude

A sign-in lasts at most 30 days, and using it doesn't extend it. Signing in again needs no restart, and no
message is lost.

On a computer, run `claude auth login`. In the container:

```bash
docker exec -it claude-listener claude auth login
docker exec claude-listener claude auth status --text   # shows when it ends, and your email address
```

1. The command prints a link. Open it in a browser on any device, and sign in with the account that owns the
   sessions.
2. The browser shows a code, because it can't reach the container. Paste the code in the terminal, at
   `Paste code here`.

Where trusted devices are required, Claude's docs limit sign-ins to 18 hours in the browser and the apps, but
not in the terminal. On a computer, a sign-in several days old was tested and worked.

Without options it signs in with a Claude subscription, which cloud sessions need. `--console` uses API
billing instead, `--email` fills in the address, and `--sso` signs in through your organization.

A cloud session in auto mode can still be refused when it posts in Slack ("Unsanctioned Communication"),
even though a message can wake it. The user has to tell that session it may post.

## Updating

| Pin | Where | How |
|---|---|---|
| Claude Code | `package.json`, `package-lock.json` | `npm install --package-lock-only --ignore-scripts --save-exact @anthropic-ai/claude-code@<version>` |
| `websocket-client` | `requirements.in`, `requirements.txt` | Edit `requirements.in`, then run the command at the top of `requirements.txt` |
| Base images | `Dockerfile` | Change the tag and the digest together |

Then run `docker compose up -d --build` on the NAS and `./manage.sh install` on each computer. On a computer,
`claude` updates itself.

## Tests

`python3 -m unittest discover -s tests`, with no packages, Slack account or `claude` needed.
