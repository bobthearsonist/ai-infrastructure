import assert from "node:assert/strict";
import { createHmac } from "node:crypto";
import { fileURLToPath } from "node:url";
import { afterEach, test } from "node:test";
import { convertV4MiniflareOptions, Miniflare, Response } from "miniflare";

const SECRET = "test-signing-secret";
const CHANNEL = "C_INBOX";
let mf;
let fires;

/** Runs the Worker on workerd; every outbound request lands in `fires` instead of the internet. */
function start({ respond = () => new Response("{}"), bindings = {} } = {}) {
  fires = [];
  mf = new Miniflare(convertV4MiniflareOptions({
    modules: true,
    scriptPath: fileURLToPath(new URL("../src/index.js", import.meta.url)),
    compatibilityDate: "2026-10-01",
    durableObjects: { QUEUE: { className: "RelayQueue", useSQLite: true } },
    bindings: {
      SLACK_SIGNING_SECRET: SECRET, SLACK_CHANNEL_ID: CHANNEL,
      ROUTINE_ID: "trig_test", ROUTINE_TOKEN: "test-token", RETRY_BASE_MS: "20", ...bindings,
    },
    async outboundService(request) {
      fires.push({ url: request.url, headers: request.headers, body: await request.json() });
      return respond(fires.length);
    },
  }));
}

afterEach(() => mf?.dispose());

function send(payload, { timestamp = Math.floor(Date.now() / 1000), secret = SECRET, tamper = "" } = {}) {
  const body = JSON.stringify(payload);
  const signature = createHmac("sha256", secret).update(`v0:${timestamp}:${body}`).digest("hex");
  return mf.dispatchFetch("http://relay/", {
    method: "POST",
    body: body + tamper,
    headers: { "x-slack-request-timestamp": String(timestamp), "x-slack-signature": `v0=${signature}` },
  });
}

const message = (fields = {}) => ({
  type: "event_callback",
  event: { type: "message", channel: CHANNEL, ts: "100.1", text: "hello", ...fields },
});
const settle = () => new Promise((resolve) => setTimeout(resolve, 400));
async function waitForFires(count) {
  for (let i = 0; i < 100 && fires.length < count; i++) await new Promise((r) => setTimeout(r, 50));
  await settle();
  assert.equal(fires.length, count);
}

test("answers Slack's URL challenge", async () => {
  start();
  const response = await send({ type: "url_verification", challenge: "abc" });
  assert.equal(await response.text(), "abc");
});

test("rejects bad, stale, tampered and missing signatures", async () => {
  start();
  assert.equal((await send(message(), { secret: "wrong" })).status, 401);
  assert.equal((await send(message(), { timestamp: Math.floor(Date.now() / 1000) - 301 })).status, 401);
  assert.equal((await send(message(), { tamper: " " })).status, 401);
  assert.equal((await mf.dispatchFetch("http://relay/", { method: "POST", body: "{}" })).status, 401);
  await waitForFires(0);
});

test("fires once with the message, channel and thread", async () => {
  start();
  assert.equal((await send(message({ thread_ts: "99.0" }))).status, 200);
  await waitForFires(1);
  assert.equal(fires[0].url, "https://api.anthropic.com/v1/claude_code/routines/trig_test/fire");
  assert.equal(fires[0].headers.get("authorization"), "Bearer test-token");
  assert.equal(fires[0].headers.get("anthropic-version"), "2023-06-01");
  assert.deepEqual(fires[0].body, { text: `channel: ${CHANNEL}\nts: 100.1\nthread_ts: 99.0\ntext:\nhello` });
});

test("a redelivered message fires once, even when deliveries overlap", async () => {
  start();
  await Promise.all([send(message()), send(message()), send(message())]);
  await waitForFires(1);
  await send(message());
  await waitForFires(1);
});

test("ignores other channels, edits, deletes, joins and Duet's own replies", async () => {
  start();
  const ignored = [
    { channel: "C_OTHER" }, { subtype: "message_changed" }, { subtype: "message_deleted" },
    { subtype: "channel_join" }, { text: "from Duet: done" }, { text: "*from Duet:* done" },
  ];
  for (const [i, fields] of ignored.entries()) {
    assert.equal((await send(message({ ts: `1.${i}`, ...fields }))).status, 200);
  }
  await waitForFires(0);
});

test("relays bot posts and messages that only mention Duet", async () => {
  start();
  await send(message({ ts: "1.1", subtype: "bot_message", bot_id: "B1" }));
  await send(message({ ts: "1.2", text: "a note from Duet: see above" }));
  await waitForFires(2);
});

test("answers Slack before a slow fire finishes", async () => {
  start({ respond: () => new Promise((resolve) => setTimeout(() => resolve(new Response("{}")), 2000)) });
  const began = Date.now();
  await send(message());
  assert.ok(Date.now() - began < 1500);
});

test("retries server errors, then stops after success", async () => {
  start({ respond: (n) => new Response("{}", { status: n < 3 ? 503 : 200 }) });
  await send(message());
  await waitForFires(3);
});

test("waits for Retry-After when rate limited", async () => {
  const times = [];
  start({
    respond: (n) => {
      times.push(Date.now());
      return n === 1 ? new Response("{}", { status: 429, headers: { "retry-after": "1" } }) : new Response("{}");
    },
  });
  await send(message());
  await waitForFires(2);
  assert.ok(times[1] - times[0] >= 950);
});

test("gives up after eight failed attempts", async () => {
  start({ respond: () => new Response("{}", { status: 500 }), bindings: { RETRY_BASE_MS: "1" } });
  await send(message());
  await waitForFires(8);
});

test("stops at the hourly cap", async () => {
  start({ bindings: { MAX_FIRES_PER_HOUR: "2" } });
  for (let i = 0; i < 5; i++) await send(message({ ts: `1.${i}` }));
  await waitForFires(2);
});

test("refuses to run without its configuration", async () => {
  start({ bindings: { ROUTINE_TOKEN: "" } });
  assert.equal((await send(message())).status, 500);
});
