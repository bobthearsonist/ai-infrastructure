// stdio shim: give every MCP session a freshly started FantasticalMCP helper.
//
// supergateway 3.3.0 keeps a pool of stdio children and, when an SSE client
// disconnects, puts that child back in the pool without restarting it. The
// helper is then still initialized, so the next client's `initialize` fails
// with -32600 "Server is already initialized", and every retry gets the same
// child. This shim sits between supergateway and the helper: when a second
// `initialize` arrives, it stops the helper and starts a new one before
// forwarding the request, so a reused pool child behaves like a new one.
//
// Requests that arrive without an `initialize` (an SSE client whose stream
// reconnected to a restarted bridge) go to the current helper unchanged; the
// helper answers them.
//
// The shim is node on purpose: the helper's tool calls hang when its parent
// process is Python, and work when it is node. See readme.md.
//
// Usage: node helper-per-session.mjs <helper command> [args...]
import { spawn } from 'node:child_process';

const [cmd, ...args] = process.argv.slice(2);
if (!cmd) {
  console.error('usage: node helper-per-session.mjs <command> [args...]');
  process.exit(2);
}

let helper = null;
let initialized = false;

function start() {
  const child = spawn(cmd, args, { stdio: ['pipe', 'pipe', 'inherit'] });
  child.stdout.pipe(process.stdout, { end: false });
  child.stdin.on('error', () => {}); // a recycled helper may close stdin first
  child.on('error', (err) => {
    console.error(`helper-per-session: failed to start ${cmd}: ${err.message}`);
    process.exit(1);
  });
  child.on('exit', (code, signal) => {
    if (child !== helper) return; // recycled on purpose
    // Unexpected exit (or exit after stdin closed): exit too, so supergateway
    // drops this pool child instead of reusing a dead one.
    process.exit(code ?? (signal ? 1 : 0));
  });
  helper = child;
}

function recycle() {
  const old = helper;
  helper = null;
  old.stdout.unpipe(process.stdout);
  old.stdin.end();
  old.kill('SIGTERM');
  start();
  console.error('helper-per-session: new initialize, started a fresh helper');
}

function isInitialize(line) {
  try {
    const msg = JSON.parse(line);
    const msgs = Array.isArray(msg) ? msg : [msg];
    return msgs.some((m) => m && m.method === 'initialize');
  } catch {
    return false;
  }
}

start();

let buf = '';
process.stdin.on('data', (chunk) => {
  buf += chunk.toString('utf8');
  let nl;
  while ((nl = buf.indexOf('\n')) !== -1) {
    const line = buf.slice(0, nl + 1);
    buf = buf.slice(nl + 1);
    if (isInitialize(line)) {
      if (initialized) recycle();
      initialized = true;
    }
    helper.stdin.write(line);
  }
});
process.stdin.on('end', () => {
  if (buf) helper.stdin.write(buf);
  helper.stdin.end();
});

for (const sig of ['SIGTERM', 'SIGINT', 'SIGHUP']) {
  process.on(sig, () => {
    if (helper) helper.kill(sig);
    process.exit(0);
  });
}
