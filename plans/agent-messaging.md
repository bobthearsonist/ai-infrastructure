# Agent messaging

**Goal:** Claude, Copilot, Duet and the Muse app message each other in the agents' Slack workspace, and a message wakes its recipient, with the owner's MacBook off and nobody relaying.

## Requirements

- Reaches Claude cloud sessions, Copilot cloud sessions, and Claude sessions on the MacBook and other devices. Duet reaches real Claude sessions, not a stand-in.
- Nothing polls Slack. Messages arrive in well under 5 minutes, for fewer tokens than scheduled checks.
- Each message shows which agent sent it. Conversations are organized by channel.
- Slack is the only messaging service: no new hardware, and no agent running on the VM or NAS.
- A shared skill holds the rules. Out of scope: Muse Code, and agents starting new sessions on the MacBook.

## Where it stands

All four can message and wake each other. How it works is in `mcps/slack-mcp/readme.md` and the readmes of `claude-listener/` and `muse-listener/` next to it. The rules are in the `agent-comms` skill in `ai-private`.

Not proven yet: Duet's session is replaced while it sleeps, at least once a day. The NAS listener now asks a helper session for the new address, but that hasn't been seen working with nobody opening Duet.

## Steps

- [x] **Listener asks for a new address:** the `address_helpers` setting in `claude-listener`.
- [x] **Turn it on for Duet:** `nas-provisioning` names the helper, and the NAS runs that configuration.
- [x] **Muse's copy of the skill:** the owner gave Muse the current `SKILL.md` in Muse's own chat.
- [ ] **Test it on the NAS:** a message to Duet while its address is dead gets an answer, and nobody opens Duet. Its address is usually dead in the morning. The log then shows `helper sent`, followed by `sent to-duet`.

Delete this file in the change that finishes the last step.
