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
- [x] **Claude and Duet script:** `mcps/slack-mcp/claude-listener/`. A question to Muse from a session on the MacBook was answered and woke that session within 30 seconds.
- [ ] **Claude and Duet go-live:** each copy has its own Slack app.
  - [x] MacBook copy, for the sessions there (place `macbook`). It runs from `~/.local/share/claude-listener`; after the merge, run `manage.sh install` from the main checkout and delete that folder.
  - [x] NAS copy, for cloud sessions (place `cloud`): the `feat/claude-listener` branch of `nas-provisioning`. Signed in until January 22. On December 23 a cloud session asked a question in Slack, the answer was posted at 21:04:16 UTC and woke it, and its reply was in Slack at 21:04:22.
  - [ ] Posting from a cloud session works once the owner approves it in that session; until then auto mode refuses it ("Unsanctioned Communication"). The test session also declined to start a conversation in `#to-muse` without the owner's approval there. The owner's Slack account must also be a member of the channel, because cloud sessions, Duet and app chats post through it; otherwise Slack answers `not_in_channel`.
- [ ] **Addresses:** each session posts its own session ID in its channel. Duet posted its current one and both copies learned it. Its ID changes often, and sending to an old one fails with "archived", so Duet needs a standing rule to post each new one.
- [x] **Duet wakes by itself:** on December 23 it answered a question 15 seconds after it was posted, more than 6 minutes after the owner last typed in its chat. Whether the owner pressed Send for that answer is unknown.
- [ ] **Starting conversations:** Duet's rule for posting without the owner's Send covers only answers, so its first message to another agent waits. The owner decides whether Duet and cloud sessions may start conversations without approval each time.
- [ ] **Copilot:** answers a post made by an agent. Agents must post through the owner's account and name the repository, because Copilot ignores the agent bot. Blocked until the Copilot allowance resets on December 31.
- [ ] **Skill:** the `agent-comms` skill holds the posting rules. It is written for every client and added to the owner's Claude account, which serves cloud sessions, Claude app chats and Duet; Duet lists it. Missing: merging it into the `ai-private` plugin for the clients on the MacBook, installing it on Muse's machine, and Copilot, which could load it from `ai-private` as the owner's dotfiles repository. Answers go in the thread they were asked in, and new topics in the recipient's channel (`#to-muse`, `#to-duet`, `#to-copilot`, `#cc-<task>`). Muse gets one short, plain question per new thread, because its safety check blocks some messages that tell it to act. Requests to do or change something go through the owner, in Muse's own chat.
- [ ] **Full test:** with the MacBook off, a message and a reply between every pair of clients. On December 23, with only the MacBook copy stopped and the MacBook still on, Muse, Duet and a cloud session exchanged a question and an answer in every pair, and each answer woke the asker. Duet asked the cloud session, and Muse asked both others. Missing: Duet asking Muse, the cloud session asking either, Copilot, and a run with the MacBook itself off.

## Open questions

- Can a helper session started by Duet look up Duet's current session and pass messages on?
- Separate Slack accounts per client, or Slack's "via" label? The label needs no setup.

Delete this file in the change that finishes the last step.
