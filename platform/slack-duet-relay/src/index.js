import { DurableObject } from "cloudflare:workers";

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const MAX_CLOCK_SKEW_S = 300;
const MAX_ATTEMPTS = 8;
const MAX_AGE = 24 * HOUR;
const DEDUPE_FOR = 7 * 24 * HOUR;
const MAX_TEXT = 65_000; // the fire endpoint rejects more than 65,536 characters
const REQUIRED = ["SLACK_SIGNING_SECRET", "SLACK_CHANNEL_ID", "ROUTINE_ID", "ROUTINE_TOKEN"];

// Everything else with a subtype is an edit, delete, join or other housekeeping event.
const MESSAGE_SUBTYPES = new Set([undefined, "bot_message", "file_share", "thread_broadcast"]);
const OWN_REPLY = /^[\s*_]*from duet\b/i;

async function verifySlack(request, body, secret) {
  const timestamp = request.headers.get("x-slack-request-timestamp") ?? "";
  const hex = /^v0=([0-9a-f]{64})$/.exec(request.headers.get("x-slack-signature") ?? "")?.[1];
  if (!hex || !/^\d+$/.test(timestamp)) return false;
  if (Math.abs(Date.now() / 1000 - Number(timestamp)) > MAX_CLOCK_SKEW_S) return false;

  const encoder = new TextEncoder();
  const key = await crypto.subtle.importKey(
    "raw", encoder.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["verify"],
  );
  const signature = Uint8Array.from(hex.match(/../g), (byte) => parseInt(byte, 16));
  // subtle.verify compares in constant time.
  return crypto.subtle.verify("HMAC", key, signature, encoder.encode(`v0:${timestamp}:${body}`));
}

function shouldRelay(event, channel) {
  return event?.type === "message"
    && event.channel === channel
    && typeof event.ts === "string"
    && MESSAGE_SUBTYPES.has(event.subtype)
    && !OWN_REPLY.test(event.text ?? "");
}

function payloadFor(event) {
  return [
    `channel: ${event.channel}`,
    `ts: ${event.ts}`,
    `thread_ts: ${event.thread_ts ?? event.ts}`,
    "text:",
    event.text ?? "",
  ].join("\n").slice(0, MAX_TEXT);
}

export default {
  async fetch(request, env) {
    if (request.method !== "POST") return new Response("Not found", { status: 404 });
    const missing = REQUIRED.filter((name) => !env[name]);
    if (missing.length) {
      console.error("missing configuration", missing.join(", "));
      return new Response("Not configured", { status: 500 });
    }

    const body = await request.text();
    if (!(await verifySlack(request, body, env.SLACK_SIGNING_SECRET))) {
      return new Response("Bad signature", { status: 401 });
    }

    let envelope;
    try {
      envelope = JSON.parse(body);
    } catch {
      return new Response("Bad request", { status: 400 });
    }
    if (envelope?.type === "url_verification") {
      return new Response(envelope.challenge, { headers: { "content-type": "text/plain" } });
    }
    const event = envelope?.event;
    if (envelope?.type === "event_callback" && shouldRelay(event, env.SLACK_CHANNEL_ID)) {
      // Stored before Slack gets its 200, so a failure here makes Slack redeliver.
      await env.QUEUE.getByName("queue").enqueue(`${event.channel}:${event.ts}`, payloadFor(event));
    }
    return new Response("ok");
  },
};

/** One instance holds the queue, so dedupe and the hourly cap are strongly consistent. */
export class RelayQueue extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.sql = ctx.storage.sql;
    this.sql.exec(`
      CREATE TABLE IF NOT EXISTS messages (
        id TEXT PRIMARY KEY,
        payload TEXT,             -- NULL once finished; the row stays for dedupe
        received_at INTEGER NOT NULL,
        next_at INTEGER NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0
      );
      CREATE TABLE IF NOT EXISTS fires (at INTEGER NOT NULL);
    `);
  }

  async enqueue(id, payload) {
    const now = Date.now();
    this.sql.exec(
      "INSERT OR IGNORE INTO messages (id, payload, received_at, next_at) VALUES (?, ?, ?, ?)",
      id, payload, now, now,
    );
    await this.schedule();
  }

  async alarm() {
    const now = Date.now();
    this.sql.exec("DELETE FROM fires WHERE at <= ?", now - HOUR);
    this.sql.exec("DELETE FROM messages WHERE received_at <= ?", now - DEDUPE_FOR);
    const expired = this.sql.exec(
      "UPDATE messages SET payload = NULL WHERE payload IS NOT NULL AND received_at <= ?", now - MAX_AGE,
    ).rowsWritten;
    if (expired) console.error("dropped messages older than 24 hours", expired);

    if (this.capacityAt() <= now) {
      const [message] = this.sql.exec(
        "SELECT * FROM messages WHERE payload IS NOT NULL AND next_at <= ? ORDER BY received_at, id LIMIT 1", now,
      ).toArray();
      if (message) await this.fire(message);
    }
    await this.schedule();
  }

  async fire(message) {
    // Every attempt counts against the cap: a failed call may still have started a run.
    this.sql.exec("INSERT INTO fires (at) VALUES (?)", Date.now());
    let status = 0;
    let retryAfter = NaN;
    try {
      const response = await fetch(
        `https://api.anthropic.com/v1/claude_code/routines/${this.env.ROUTINE_ID}/fire`,
        {
          method: "POST",
          headers: {
            authorization: `Bearer ${this.env.ROUTINE_TOKEN}`,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
          },
          body: JSON.stringify({ text: message.payload }),
          signal: AbortSignal.timeout(30_000),
        },
      );
      status = response.status;
      retryAfter = Number(response.headers.get("retry-after") ?? NaN);
      await response.body?.cancel();
    } catch (error) {
      console.error("fire request failed", message.id, error.name);
    }

    if (status >= 200 && status < 300) {
      this.finish(message.id);
      console.log("fired", message.id);
      return;
    }
    // Rate limiting starts no run, so only the age limit ends those retries.
    const attempts = message.attempts + (status === 429 ? 0 : 1);
    if (attempts >= MAX_ATTEMPTS) {
      this.finish(message.id);
      console.error("gave up", message.id, status);
      return;
    }
    const base = Number(this.env.RETRY_BASE_MS ?? 30_000);
    const delay = retryAfter >= 0 ? retryAfter * 1000 : Math.min(base * 2 ** message.attempts, HOUR);
    this.sql.exec(
      "UPDATE messages SET attempts = ?, next_at = ? WHERE id = ?", attempts, Date.now() + delay, message.id,
    );
    console.warn("will retry", message.id, status, delay);
  }

  finish(id) {
    this.sql.exec("UPDATE messages SET payload = NULL WHERE id = ?", id);
  }

  /** When the hourly cap next allows a fire; 0 means now. */
  capacityAt() {
    const cap = Number(this.env.MAX_FIRES_PER_HOUR ?? 20);
    const recent = this.sql.exec(
      "SELECT at FROM fires WHERE at > ? ORDER BY at DESC LIMIT ?", Date.now() - HOUR, cap,
    ).toArray();
    return recent.length < cap ? 0 : recent.at(-1).at + HOUR;
  }

  async schedule() {
    const { next } = this.sql.exec(
      "SELECT MIN(next_at) AS next FROM messages WHERE payload IS NOT NULL",
    ).one();
    if (next !== null) await this.ctx.storage.setAlarm(Math.max(next, this.capacityAt(), Date.now()));
  }
}
