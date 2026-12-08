# Plan: Move reusable Graphify tooling to the public `ai` repo

## Goal

Move the reusable Graphify workspace hooks, installer, generic docs/diagrams, and AI client reminder hooks out of `ai-infrastructure` into the public `ai` repository, while keeping work-specific allowlist entries local and keeping the patched engine/MCP Dockerfile in the Graphify fork. Retire the duplicate copies from `ai-infrastructure` once the moved copies are verified.

*This plan lives in `ai-infrastructure` because the goal's final change (retiring the old copies and replacing the setup doc with a link) lands here. Delete this file in that final change.*

## Migration map

```plantuml
@startuml
!theme plain
skinparam backgroundColor #FFFFFF
skinparam defaultFontName "Segoe UI"
skinparam defaultFontSize 13
skinparam roundCorner 10
skinparam shadowing false
skinparam nodesep 24
skinparam ranksep 24
skinparam ArrowColor #475569
skinparam ArrowFontSize 11
skinparam rectangle {
  FontColor #0F172A
  BackgroundColor #FFFFFF
  BorderColor #64748B
  BackgroundColor<<dest>> #EFF6FF
  BorderColor<<dest>> #2563EB
  BackgroundColor<<local>> #DCFCE7
  BorderColor<<local>> #15803D
}
hide stereotype

title Graphify tooling migration: ai-infrastructure -> public ai repo

package "Current source: ai-infrastructure (main)" as src #F8FAFC {
  rectangle "**Git rebuild tooling**\nscripts/graphify/install.sh\nscripts/graphify/bin/\nscripts/graphify/tests/" as s_hooks
  rectangle "**Docs & diagrams**\ndocs/graphify-workspace-setup.md\nscripts/graphify/README.md" as s_docs
  rectangle "**AI client reminders**\nclients/graphify-hooks/.claude/" as s_rem
  rectangle "**Workspace allowlist**\nscripts/graphify/workspace.graphifyignore" as s_ign
}

package "Destination: public ai repo" as dst #EFF6FF {
  rectangle "**Opt-in host tooling**\nai/scripts/graphify/\n<i>(not in ai's own .githooks)</i>" <<dest>> as d_hooks
  rectangle "**Generic runbook & diagrams**\nai/scripts/graphify/README.md" <<dest>> as d_docs
  rectangle "**Opt-in client plugin**\nai/plugins/graphify-reminders/\n<i>Registered in .claude-plugin/marketplace.json</i>" <<dest>> as d_rem
  rectangle "**Generic allowlist example**\nai/scripts/graphify/workspace.graphifyignore.example" <<dest>> as d_ign
}

package "Stays local (not published)" as loc #F0FDF4 {
  rectangle "**Live work allowlist**\nC:\\Repositories\\.graphifyignore\n<i>Real work repo names + generated worktree block</i>" <<local>> as d_local
}

s_hooks -[#2563EB,thickness=2]right-> d_hooks : move
s_docs -[#2563EB,thickness=2]right-> d_docs : combine & sanitize
s_rem -[#2563EB,thickness=2]right-> d_rem : package as plugin
s_ign -[#2563EB,thickness=2]right-> d_ign : extract generic rules
s_ign -[#15803D,dashed]right-> d_local : keep real repo list local
@enduml
```

## Source-to-destination mapping

| Current location (`ai-infrastructure`) | Destination | Action |
| --- | --- | --- |
| `scripts/graphify/install.sh`, `bin/`, `tests/` | `ai/scripts/graphify/` | Move as opt-in host tooling (not under `ai/.githooks/`). Update `install.sh` to preserve an existing `.graphifyignore` by default. |
| `scripts/graphify/README.md`, `docs/graphify-workspace-setup.md` | `ai/scripts/graphify/README.md` | Combine into one generic runbook with inline PlantUML diagrams. Keep any work-specific notes private. |
| `scripts/graphify/workspace.graphifyignore` | `ai/scripts/graphify/workspace.graphifyignore.example` | Strip work repo names and ship as an example only; keep the live `C:\Repositories\.graphifyignore` local. |
| `clients/graphify-hooks/.claude/` | `ai/plugins/graphify-reminders/` | Package as an opt-in Claude Code / Copilot CLI plugin and register in `ai/.claude-plugin/marketplace.json`. |

### What stays put

- **`ai-infrastructure/README.md`**: keeps the top-level system diagram and updates its Graphify link to point to `ai/scripts/graphify/README.md`.
- **`graphify-fork-0.9.125`**: keeps the patched Python engine, `/graphify` skill source, and optional Streamable HTTP MCP `Dockerfile` (future packaging: versioned wheel on a fork GitHub Release + single installer entry point).
- **Local host runtime**: `C:\Repositories\graphify-out\graph.json`, `C:\Repositories\.graphifyignore`, `~/.local/bin/`, and `~/ai/local.yaml` keep their current paths. No full graph rebuild or container migration is needed.

## Steps

- [ ] **1. Port and sanitize host tooling in `ai`** (PR in `bobthearsonist/ai`)
  - Copy `scripts/graphify/{install.sh, bin/, tests/}` into `ai/scripts/graphify/`.
  - Replace `workspace.graphifyignore` with a sanitized `workspace.graphifyignore.example` (no work repo names) and make `install.sh` leave an existing `<scan_root>/.graphifyignore` untouched unless explicitly requested.
  - Combine `scripts/graphify/README.md` and generic sections of `docs/graphify-workspace-setup.md` into `ai/scripts/graphify/README.md`.
  - Verify `sh scripts/graphify/tests/test-hooks.sh` and `pytest`/`python -m unittest` on `test_worktree_list.py` pass, and dry-run `install.sh` against scratch paths.

- [ ] **2. Package reminder hooks as an opt-in plugin in `ai`** (PR in `bobthearsonist/ai`)
  - Create `ai/plugins/graphify-reminders/` with `.claude-plugin/plugin.json`, `hooks/graphify-reminder.sh`, `hooks/hooks.json`, and regression tests.
  - Register `graphify-reminders` in `ai/.claude-plugin/marketplace.json`.
  - Verify reminders fire once (not twice) in both Claude Code and Copilot CLI before removing workspace-level `.claude/settings.json` hook entries.

- [ ] **3. Cut over host install and verify against the live workspace graph**
  - Re-run `install.sh --dry-run` and `install.sh` from `ai/scripts/graphify/`.
  - Confirm a commit in a selected sibling worktree updates `C:\Repositories\graphify-out\graph.json` and `graphify query` resolves it from that worktree.

- [ ] **4. Retire old copies from `ai-infrastructure` and delete this plan** (final PR/commit in `bobthearsonist/ai-infrastructure`)
  - Remove `scripts/graphify/`, `clients/graphify-hooks/`, and `docs/graphify-workspace-setup.md` (or leave a short pointer if external links still need it).
  - Update `ai-infrastructure/README.md` to link to the new public runbook in `ai`.
  - Delete `plans/graphify-tooling-migration.md`.
