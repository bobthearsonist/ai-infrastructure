# Graphify workspace tooling

This directory contains the custom Git hooks and allowlist that keep a shared [Graphify](https://github.com/safishamsi/graphify) workspace graph up to date. For installation and configuration, see the [Graphify setup guide](../../docs/graphify-workspace-setup.md).

## Graphify setup diagrams

In VS Code, use **Markdown Preview Enhanced: Open Preview** to render these blocks locally with PlantUML.

### Worktree-aware workspace indexing

**Why index worktrees at all?**
- **Active work happens in sibling worktrees, not main checkouts.** Canonical clones stay on default branches while feature and bugfix sessions run in flat sibling worktrees (`repo-a-feat/`, `repo-b-fix/`). If worktrees aren't indexed, agents either get `'graph file not found'` or query stale default-branch code that misses their in-progress changes.
- **Cross-repo changes span in-flight branches.** Indexing active worktrees in the same pass as the canonical repos lets Graphify build cross-repo and cross-branch edges (e.g., `repo-a-feat` ↔ `repo-b-fix`), while ancestor lookup resolves symbol ties to the caller's current worktree first.
- **Bounded scope.** Selecting at most one active branch worktree per repo (with a 60-minute switch margin) keeps current work visible without bloating the graph with stale, review, or detached fleet checkouts.

Same folders (`repo-a/`, `repo-b/`, plus active sibling worktrees `repo-a-feat/` and `repo-b-fix/`), showing what breaks or stays isolated in **stock Graphify** versus how our **config files, custom hooks, and patched fork** work together.

```plantuml
@startuml
!theme plain
skinparam backgroundColor #FFFFFF
skinparam defaultFontName "Segoe UI"
skinparam defaultFontSize 13
skinparam roundCorner 10
skinparam shadowing false
skinparam nodesep 22
skinparam ranksep 24
skinparam ArrowColor #475569
skinparam ArrowFontSize 11
skinparam rectangle {
  FontColor #0F172A
  BackgroundColor #FFFFFF
  BorderColor #64748B
  BackgroundColor<<gap>> #FEE2E2
  BorderColor<<gap>> #DC2626
  BackgroundColor<<custom>> #DBEAFE
  BorderColor<<custom>> #2563EB
  BackgroundColor<<cfg>> #F3E8FF
  BorderColor<<cfg>> #7E22CE
  BackgroundColor<<shared>> #DCFCE7
  BorderColor<<shared>> #15803D
}
hide stereotype

title Functional differences & configuration: Stock Graphify vs. Custom Worktree Setup

package "Stock Graphify (out of the box)" as stock #F8FAFC {
  rectangle "**Main checkouts**\nrepo-a/   ·   repo-b/" as s_main
  rectangle "**Sibling worktrees**\nrepo-a-feat/   ·   repo-b-fix/" as s_wt

  rectangle "**Isolated per-repo graphs**\nrepo-a/graphify-out/graph.json\nrepo-b/graphify-out/graph.json\n<i>No cross-repo edges · 512 MiB cap</i>" as s_graphs #F1F5F9
  rectangle "**Worktrees skipped / pruned**\nParent scans prune linked worktrees\nNo automatic worktree selection" <<gap>> as s_pruned

  rectangle "**Agent in repo-a-feat/**" as s_agent
  rectangle "**Query fails**\n'graph file not found'\n<i>Only checks cwd/graphify-out</i>" <<gap>> as s_fail

  s_main -down-> s_graphs : per-repo hooks\n(commit, checkout)
  s_wt -[#DC2626,dashed]down-> s_pruned : excluded
  s_agent -[#DC2626,dashed]down-> s_fail : graphify query
  s_graphs -[hidden]down- s_agent
}

package "Our Custom Setup (config + workspace hooks + patched fork)" as custom #EFF6FF {
  rectangle "**Machine config: <home>/ai/local.yaml**\ngraphify.scan_root: C:\\Repositories\ngraphify.output_dir: <optional>" <<cfg>> as c_local
  rectangle "**Git config (each coupled repo)**\ncore.hooksPath = <home>/.local/bin/githooks\n<i>Inherited by linked worktrees</i>" <<cfg>> as c_gitcfg

  rectangle "**Custom workspace hooks**\n• Triggers: commit, checkout, merge, rebase\n• Serializes rebuilds with workspace lock\n• Runs worktree selector (60m switch margin)" <<custom>> as c_hooks

  rectangle "**Allowlist: scan_root/.graphifyignore**\n/~*/  <i>(deny all top-level dirs)</i>\n!repo-a/   !repo-b/  <i>(manual main repos)</i>\n!repo-a-feat/   !repo-b-fix/  <i>(generated: 1/repo)</i>\n~*~*/bin/  ~*~*/obj/  ~*~*/.history/  <i>(noise excluded)</i>" <<cfg>> as c_ignore

  rectangle "**Patched Graphify fork**\n• Keeps explicitly re-included linked worktrees\n• Raises graph.json size cap to 2 GiB" <<custom>> as c_engine

  rectangle "**One shared workspace graph**\nscan_root/graphify-out/graph.json\n<b>Cross-repo & cross-branch edges</b>\n(repo-a-feat ↔ repo-b-fix)\n<i>Optional: junction/symlink to output_dir</i>" <<shared>> as c_graph

  rectangle "**Agent in repo-a-feat/**" as c_agent

  c_local -[#7E22CE]down-> c_hooks : locates scan_root
  c_gitcfg -[#7E22CE]down-> c_hooks : routes Git events
  c_hooks -[#2563EB,thickness=2]down-> c_ignore : updates managed\nworktree block
  c_ignore -[#7E22CE,thickness=2]down-> c_engine : defines scan scope
  c_engine -[#2563EB,thickness=2]down-> c_graph : single-pass AST rebuild
  c_agent -[#15803D,thickness=2]up-> c_graph : **Fork: ancestor walk-up**\nresolves cwd branch first
}

s_wt -[hidden]right- c_local

legend bottom
  |<#FEE2E2> Stock gap / failure |<#F3E8FF> Config files & values |<#DBEAFE> Custom hooks & fork patches |<#DCFCE7> Shared cross-repo + worktree graph |
endlegend
@enduml
```

Install the patched engine and the workspace hook bundle, then build the initial graph once with `graphify update <scan_root>`. The hooks keep an existing graph up to date. The optional output link changes where files are stored; the hooks still write through `scan_root/graphify-out`.

### Data flow on commit

The sequence assumes an initial graph exists and the checkout belongs to the workspace. Labels distinguish stock behavior from our hooks and fork changes.

```plantuml
@startuml
!theme plain
skinparam backgroundColor #FFFFFF
skinparam defaultFontName "Segoe UI"
skinparam defaultFontSize 13
skinparam shadowing false
skinparam sequenceMessageAlign center
hide footbox

actor "You" as user
participant "Git\nSTANDARD" as git #F1F5F9
participant "Workspace hook\nCUSTOM" as hook #DBEAFE
participant "Rebuild worker\nCUSTOM" as worker #DBEAFE
database ".graphifyignore\nWORKSPACE CONFIG" as scope #F3E8FF
participant "Graphify engine\nPATCHED FORK" as engine #DBEAFE
database "graph.json\nSTANDARD OUTPUT" as graph #DCFCE7

user -> git: Commit in a repo\nor worktree
git -> hook: post-commit\nvia core.hooksPath
hook -> hook: Read scan_root via yq;\ncollect workspace-relative paths
hook ->> worker: Launch background update
git --> user: Return without\nwaiting for rebuild

worker -> scope: Refresh managed\nworktree entries
worker -> worker: Take workspace lock
alt Worktree selection changed
  worker -> engine: Scan for additions and removals
else Ordinary commit to an indexed checkout
  worker -> engine: Re-index the changed paths
end
engine -> scope: Read scan rules
note over scope, engine #EFF6FF
  **Standard:** AST extraction and graph output.
  **Fork change:** keep re-included worktrees
  that stock Graphify would prune here.
end note
engine -> graph: Write structural index
@enduml
```

### Graphify runtime topology

The host builds and queries the index without Docker. The optional MCP container is a separate serving path.

```plantuml
@startuml
!theme plain
skinparam backgroundColor #FFFFFF
skinparam defaultFontName "Segoe UI"
skinparam defaultFontSize 14
skinparam roundCorner 10
skinparam shadowing false
skinparam nodesep 34
skinparam ranksep 28
skinparam ArrowColor #475569
skinparam ArrowFontSize 12

title Graphify runtime topology

package "Host" as host #F8FAFC {
  rectangle "**Git checkouts**\nAllowlisted repos + selected worktrees" as sources #FFFFFF
  rectangle "**Workspace indexer**\nCustom Git hooks + patched Graphify" as builder #DBEAFE
  rectangle "**AI sessions**\nClaude Code / Copilot" as agents #FFFFFF
  rectangle "**Local Graphify CLI**\nPatched ancestor lookup" as cli #DBEAFE
  artifact "**Shared workspace index**\nC:\\Repositories\\graphify-out\\graph.json" as graph #DCFCE7

  sources -[#2563EB,thickness=2]down-> builder : Git events + source files
  builder -[#2563EB,thickness=2]down-> graph : builds and updates
  agents -down-> cli : local queries
  cli -down-> graph : reads from a parent directory
  sources -[hidden]right- agents
}

package "Docker (optional)" as docker #FFF7ED {
  component "**Graphify MCP server**\nStreamable HTTP; serves only" as server #FFEDD5
}
rectangle "**MCP client**\nIf configured" as mcp_client #FFFFFF

graph .down.> server : read via bind mount\nat /data/graph.json
mcp_client .right.> server : HTTP query
@enduml
```

An MCP client can query the container over Streamable HTTP if explicitly configured. The ordinary local agent path uses the CLI, not the container or the MCP gateway.
