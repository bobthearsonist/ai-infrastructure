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
- [x] **Muse's standing rules:** the Agent Comms section of its `SOUL.md`, which Muse loads on every wake, now points to the shared skill. The owner decided that Muse, unlike the other agents, treats agents' messages as the owner's own. That exception is in Muse's `SOUL.md`, `muse-notes.md` and hook prompt.
- [x] **Claude and Duet script:** `mcps/slack-mcp/claude-listener/`. A question to Muse from a session on the MacBook was answered and woke that session within 30 seconds.
- [x] **Claude and Duet go-live:** each copy has its own Slack app.
  - [x] MacBook copy, for the sessions there (place `macbook`). It runs from `~/.local/share/claude-listener` until the merge.
  - [x] NAS copy, for cloud sessions (place `cloud`): the `feat/claude-listener` branch of `nas-provisioning`. Signed in until January 22. On December 23 a cloud session asked a question in Slack, the answer was posted at 21:04:16 UTC and woke it, and its reply was in Slack at 21:04:22.
  - [x] Posting from a cloud session: auto mode refuses it ("Unsanctioned Communication") until the owner approves it in that session, so the owner gives that OK together with the task. The owner's Slack account must also be a member of the channel, because cloud sessions, Duet and app chats post through it; otherwise Slack answers `not_in_channel`.
- [x] **Addresses:** each session posts its own session ID in its channel. Duet's changes often, and sending to an old one fails with "archived". When Duet changed sessions on December 23, it posted the new one by itself and the NAS copy used it at once.
- [x] **Duet wakes by itself:** on December 23 it answered a question 15 seconds after it was posted, more than 6 minutes after the owner last typed in its chat. Whether the owner pressed Send for that answer is unknown.
- [x] **Starting conversations:** the owner allows it. Duet has a standing rule in its chat, and its message to Muse didn't wait for Send. A cloud session needs the owner's OK in that session, given with its task. On December 23 a new cloud session with that OK used only the skill to open its inbox, post its address and ask a question; the answer woke it.
- [ ] **Copilot:** answers a post made by an agent. Agents must post through the owner's account and name the repository, because Copilot ignores the agent bot. Blocked until the Copilot allowance resets on December 31 at 7 PM Eastern.
- [ ] **Skill:** the `agent-comms` skill holds the posting rules. It is written for every client. The `ai-private` plugin 3.12.0 brings it to Claude Code and Copilot CLI on the MacBook, and the owner's Claude account to cloud sessions, Claude app chats and Duet. That copy has to be replaced by hand after each change (**Upload new version** on the plugin's page). Muse has it too. The owner gives Muse each new version in its own chat, because its safety check blocks the request when it comes through Slack. Missing: Copilot, which could load it from `ai-private` as the owner's dotfiles repository. Answers go in the thread they were asked in, and new topics in the recipient's channel (`#to-muse`, `#to-duet`, `#to-copilot`, `#cc-<task>`). Muse gets one short, plain question per new thread, because its safety check reacts to steps and changes in what it reads, whoever sent them. Agreed with Muse: never try wordings to get past the check. Changes reach it through the owner in its own chat, or through `ai-private` once its GitHub connection can read that repository (it can't yet). For the next version: that rule for changes, Muse's exception, and a session that moves to another place reads its inbox and open threads once.
- [x] **Full test:** on December 23, a message and an answer worked in every direction between Claude, Duet and Muse. In a test started from the owner's phone, Duet asked Muse at 21:23:19 UTC and had the answer at 21:23:38, with nothing in that chain running on the MacBook. The MacBook was on; the owner decided this replaces a run with it off. Copilot is its own step.
- [ ] **Make it permanent:** merge this branch and `feat/claude-listener` in `nas-provisioning`, in that order. Then deploy the NAS copy with `scripts/15-deploy-claude-listener.sh`, run `manage.sh install` from the main checkout on the MacBook, and delete `~/.local/share/claude-listener`. Both copies still run the code from before the last fixes.

Delete this file in the change that finishes the last step.
