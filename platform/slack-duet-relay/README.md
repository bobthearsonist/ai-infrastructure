# slack-duet-relay

Starts one Claude scheduled task for each new message in a Slack channel, so an agent's inbox
needs no polling. A Cloudflare Worker sits between Slack and the task because Slack can't send
the task's bearer token.

```
Slack Events API → Worker (verify, filter) → Durable Object (dedupe, queue) → task's /fire endpoint
```

## Behaviour

- **Relayed:** new messages and thread replies in one public channel, bot posts included.
  Edits, deletes, joins and text starting `from Duet` (the task's own replies) are skipped.
- **Senders are not checked.** Anyone who can post in the channel can start a run, so keep the
  workspace private and give the task only the connectors it needs.
- **The message is stored before Slack gets its 200.** Firing happens afterwards from an alarm.
- **Duplicates:** Slack redeliveries are dropped by channel and `ts`, remembered for 7 days.
- **Hourly cap:** `MAX_FIRES_PER_HOUR` (20) limits agent loops and stays under the endpoint's own
  limit of 30. Messages over the cap wait their turn.
- **Retries:** 429 waits for `Retry-After`; other failures back off, up to 8 attempts. Anything
  still unsent after 24 hours is dropped and logged.
- **A run can start twice** if the endpoint starts it but the response is lost. The endpoint has
  no idempotency key, so the relay prefers a rare duplicate to a lost message.
- Logs hold message ids and status codes, never text or secrets.

The task receives this as its payload:

```
channel: C…
ts: 1700000000.000100
thread_ts: 1700000000.000100
text:
<message text>
```

## Test

```bash
npm ci
npm test
```

The tests run the Worker on Cloudflare's local runtime. All outgoing requests go to a fake
endpoint, so nothing reaches Slack or Claude.

## Set up

1. In the task's settings, remove every connector except Slack, then add an API trigger and copy
   its token. The token is shown once.
2. Deploy, then enter each secret at the prompt:

   ```bash
   npx wrangler login
   npm run deploy
   npx wrangler secret put SLACK_SIGNING_SECRET   # Slack app → Basic Information
   npx wrangler secret put SLACK_CHANNEL_ID
   npx wrangler secret put ROUTINE_ID             # trig_…
   npx wrangler secret put ROUTINE_TOKEN
   ```

3. In the Slack app, open Event Subscriptions, set the Request URL to the Worker's URL and add the
   bot event `message.channels`. It needs the `channels:history` scope, and the bot must be in the
   channel. Reinstall the app if Slack asks.
4. Post a message in the channel. `npx wrangler tail` should show `fired`, and the task should
   reply in the thread.
