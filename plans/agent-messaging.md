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

What doesn't hold yet: Duet's session is replaced while it sleeps, at least once a day, and then nothing can wake it until somebody opens it.

## Steps left

- [ ] **Listener asks for a new address:** the `address_helpers` setting in `claude-listener`, on the branch `fix/duet-address` of this repository.
- [ ] **Turn it on for Duet:** the branch `fix/duet-address` in `nas-provisioning` names the helper, a cloud session called `duet-waker`. The owner chose "Always allow" for its send-message tool. Merge it after the listener change, then update both main checkouts and run `scripts/15-deploy-claude-listener.sh`.
- [ ] **Test it on the NAS:** a message to Duet while its address is dead gets an answer, and nobody opens Duet. Its address is usually dead in the morning. The log then shows `helper sent`.
- [ ] **Muse's copy of the skill:** the owner gives Muse the current `SKILL.md` in Muse's own chat, plus one line for its `muse-notes.md`: when it asks an agent something for somebody else, it notes who wants the answer and passes it on. Done when Muse says which files it changed.

Delete this file in the change that finishes the last step.
