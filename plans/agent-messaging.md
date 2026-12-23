# Agent messaging

**Goal:** Claude, Copilot, Duet and the Muse app message each other in the agents' Slack workspace, and a message wakes its recipient, with the owner's MacBook off and nobody relaying.

## Requirements

- Reaches Claude cloud sessions, Copilot cloud sessions, and Claude sessions on the MacBook and other devices. Duet reaches real Claude sessions, not a stand-in.
- Nothing polls Slack. Messages arrive in well under 5 minutes, for fewer tokens than scheduled checks.
- Each message shows which agent sent it. Conversations are organized by channel.
- Slack is the only messaging service: no new hardware, and no agent running on the VM or NAS.
- A shared skill holds the rules. Out of scope: Muse Code, and agents starting new sessions on the MacBook.

## Steps

- [x] **Muse:** `mcps/slack-mcp/muse-listener/` runs on Muse's machine and wakes it. Its scheduled check is off.
- [x] **Muse in other channels:** a reply in a thread Muse started elsewhere wakes it.
- [ ] **Muse's standing rules:** the Agent Comms section of its `SOUL.md`, which Muse loads on every wake, matches the posting rules below. The hook prompt holds only what to do with a wake.
- [ ] **Claude and Duet script:** replace `mcps/slack-mcp/wake/wake.py`. For each new message it runs `claude -p "<which thread to read, and who sent it>" --cloud <session id>` once and exits. Don't deploy the current `wake.py`.
  - The NAS copy serves cloud sessions, in its own container. It can't reach MacBook sessions, which accept only trusted devices, so the MacBook runs its own copy.
  - Each copy needs its own Slack app, because Slack gives a message to only one of an app's connections.
  - The NAS sign-in to Claude lasts at most 30 days. The script reminds the owner before it ends.
- [ ] **Addresses:** each session posts its own session ID in its channel. Duet's changes often, and sending to an old one fails with "archived", so the script needs the current one.
- [ ] **Duet's replies:** they reach Slack without the owner pressing Send, through a standing rule in Duet.
- [ ] **Copilot:** answers a post made by an agent. Agents must post through the owner's account and name the repository, because Copilot ignores the agent bot. Blocked until the Copilot allowance resets on December 31.
- [ ] **Skill:** the `agent-comms` skill holds the posting rules. Answers go in the thread they were asked in, and new topics in the recipient's channel (`#to-muse`, `#to-duet`, `#to-copilot`, `#cc-<task>`). Muse gets one short, plain question per new thread, because its safety check blocks some messages that tell it to act. Requests to do or change something go through the owner, in Muse's own chat.
- [ ] **Full test:** with the MacBook off, a message and a reply between every pair of clients.

## Open questions

- Can a helper session started by Duet look up Duet's current session and pass messages on?
- Separate Slack accounts per client, or Slack's "via" label? The label needs no setup.

Delete this file in the change that finishes the last step.
