# Screen Specifications

## Global Interaction Specs
### Operator Pulse
Purpose:
- Give the shell a single operator-grade summary of blocked work, runtime health, and active execution.

Behavior:
- Prioritize blocked approvals first, daemon degradation second, active execution third, and healthy idle posture last.
- Surface mode, health, blocked-work, and run-state badges without relying on a persistent informational banner.
- Reserve the global banner region for degraded runtime conditions that need explicit recovery attention.

### Workspace Notices
Purpose:
- Give degraded workspaces one consistent inline recovery surface when live-store refreshes fail or the daemon falls back.

Behavior:
- Reuse the same inline notice card across Search, Context Packs, Approvals, Runs, Operations, and Memory.
- Prefer retry plus Settings recovery actions instead of each view inventing its own banner copy.
- In LIVE mode, show daemon outage and schema-drift posture before local per-view warnings; suppress this notice in MOCK mode.

### A) Command Palette (⌘K)
Purpose:
- Universal command center for operator actions, recovery, navigation, workflows, and entities.

Behavior:
- Search across quick actions, recovery actions, sections, workflows, chats, runs, packs, and raw CLI commands.
- Frame the top of the sheet as triage first: what needs attention now, what needs clarification, and what can safely wait.
- Show result categories, keyboard hints, and risk/accessory labels inline.
- Selecting a result updates a detail inspector before execution.
- Return opens the selected result; double-click opens from the result list.

### B) Streaming + Long-Running Tasks
Purpose:
- Maintain situational awareness and control over active commands.

Behavior:
- Unified Run Drawer (bottom) shows active run status, elapsed time, and controls.
- Streaming logs append in real-time in runner and run detail views.
- Relaunch recovery restores known active/last runs and offers “Reconnect” for live streams.
- Cancel semantics (`⌘.`):
- Best effort cancel request is sent to runtime.
- UI status moves to `canceling` until terminal state is known.
- If backend cannot cancel, UI shows “cancel request submitted; backend may continue.”

### C) Approvals (Safety Gate)
Behavior:
- Side-effecting actions route to Approvals Inbox by default policy.
- Detail panel includes:
- What happens.
- Why approval is required.
- Preview/diff when available.
- Options: “Approve once” and “Always allow for this command/preset.”
- Approve/deny outcome is logged to decision/event records.

### D) Entity Addressing + Deep Links
Behavior:
- Every key object can be opened by stable ID and copied as local deep link.
- “Copy Link” exists for sessions, messages, runs, traces, approvals, packs, and search items.
- Deep links support both entity routes like `secondbrain://runs/<id>` and direct workspace routes like `secondbrain://settings` or `secondbrain://new-chat`.
- Route resolution is shared with command-center navigation so opening an entity clears stale cross-surface selection state.
- Canonical links should use workspace nouns (`secondbrain://chats/<id>`, `secondbrain://context-packs/<id>`, `secondbrain://approvals/<id>`) rather than legacy query-style `open?type=...` links when the UI generates new links.

### E) Unified Search
Behavior:
- Single query across docs/chats/decisions/events/runs.
- Filters: source type, time range, tags, status.
- Preview pane actions: Open, Pin, Export, Copy cite, Start chat with selected.
- Shell entry points such as `⌘F`, command-center Search selection, and `secondbrain://search?q=...` links should land in Search with the query field focused and any provided query prefilled.

## Global: Command Palette (⌘K)
Purpose:
- Act as the global command center for navigation, operator actions, recovery, workflows, and entities.

Primary actions:
- Search quick actions, recovery actions, navigation targets, workflows, commands, and entities.
- Open the selected result into its native workspace.
- Jump into Terminal with discovered commands or workflows.

Inputs/filters:
- Query text.

Data shown:
- Quick actions such as new chat, terminal, refresh, last command, and cancel active run.
- Recovery actions derived from daemon/schema diagnostics.
- Sidebar sections, workflow shortcuts, chats, runs, packs, and commands with category/accessory labels.

Loading states:
- Uses cached workspace entities; no dedicated loading mode beyond workspace refresh.

Empty states:
- “No result selected” in the inspector and zero-result search state when query misses.

Error states:
- Recovery actions continue to appear even when daemon connectivity is degraded.

Edge cases:
- Results can shrink after a workspace refresh; selection should fall back to the first visible result.

Keyboard shortcuts:
- `⌘K` open palette, `↩` open selected, `Esc` close.

---

## 1) Onboarding
Purpose:
- Connect user workspace and daemon, then validate first-run readiness.

Primary actions:
- Select workspace (default `/opt/SecondBrain`).
- Connect/start daemon.
- Run first-run checklist items.

Inputs/filters:
- Workspace path.
- Daemon URL/port.
- Auth token field (auto-populated when local token file exists).

Data shown:
- Daemon health.
- Schema sync status.
- Checklist progress: ingest, search, chat.

Loading states:
- Health ping spinner.
- Schema sync spinner.

Empty states:
- “No workspace selected yet. Choose a folder to continue.”

Error states:
- Daemon down: “Couldn’t reach local daemon. Start `sb serve` or use CLI fallback.”
- Invalid token: “Authentication failed. Check local token file or paste a valid token.”

Edge cases:
- Workspace moved/unmounted.
- Token file exists but malformed.

Keyboard shortcuts relevant:
- `⌘,` opens settings if onboarding skipped.

---

## 2) Agent Workspace
Purpose:
- Provide a Codex-style landing surface for continuing conversations, launching workflows, and supervising blocked work.

Primary actions:
- Launch quick actions (New Chat, Open Terminal, Review Approvals, Inspect Runs).
- Jump directly into recent conversations and schema-backed workflow cards.

Inputs/filters:
- Time window filter (24h / 7d).

Data shown (ordered):
- Conversation queue: latest chats with model and timestamp.
- Launchpad: curated workflow cards derived from discovered CLI capabilities.
- Operational pulse: pending approvals and latest runs.
- Summary cards: conversation count, approvals, active runs, context packs.

Loading states:
- Card-level skeletons.

Empty states:
- “No recent activity. Start by opening Terminal or a new chat.”

Error states:
- Data source unavailable: card-level warning with retry.

Edge cases:
- Partial data (e.g., no trace rows, but chat exists).

Keyboard shortcuts relevant:
- `⌘N` New Chat, `⌘R` Run last command.

---

## 3) Chat
Purpose:
- Manage conversational sessions in a desktop-agent workspace with runtime visibility, slash execution, and context pinning.
- Use the chat surface as the primary intent-capture layer: outcome, constraints, delegation boundary, orchestration transparency, and verification receipts.

Primary actions:
- Start session, send message, continue prior session.
- Pin latest assistant message to a context pack.
- Reset per-chat runtime overrides or route into approvals.
- Run recommended slash workflows and raw slash commands from the operator rail.
- Review changed files and patch evidence for the focused run without leaving the chat thread.
- Accept, reject, or draft commit commands for focused task edits from the same chat workspace.
- Inspect live repo state for reviewed task files and stage, unstage, discard, or commit without leaving chat.
- Record task finalization state from the same thread: ready, committed, delivered, and final handoff summary.
- Publish delivered task results as versioned artifacts so they stay reopenable from the desktop shell after relaunch.
- Switch between prior published result generations for the active task from the same delivery surface.
- Copy a stable published-result deep link for the selected delivered result generation.
- Inspect artifact-backed result provenance from the same delivery surface: source trace kind, event counts, and run artifact directory.
- Export a structured markdown result brief for the selected published generation and copy or open it from the same delivery surface.
- Export a machine-readable result manifest beside the markdown brief so the delivery package can be reopened or handed off without parsing UI state.
- Render result-package actions consistently across Chat, Runs, Home, and the command center from one shared package contract.
- Export a stable `published-result-lineage.json` beside each delivered result package so artifact history survives beyond the local shell state.
- Expose runtime follow-up actions for delivered results, including rerun, trace replay, and task-resume handoff into Terminal when the CLI surface supports them.

Inputs/filters:
- Session rail selection.
- Message composer.
- Slash command filter and runner.

Data shown (ordered):
- Conversation rail: recent sessions and draft/live state with fast new-thread entry, but lighter summary chrome than the older dashboard-style session strip.
- Conversation workspace: a compact top bar, one status strip for approval or runtime recovery, a transcript that owns the center height, and a bottom-docked multiline composer that stays visible while the thread scrolls.
- Operator rail: progressive disclosure instead of a permanent wall of tools. Keep it closed by default and open it only when the user explicitly asks for guidance, edits, delivery, or advanced controls.
- `Guide`: compact `What Matters Now` summary plus recommended workflows.
- `Edits`: focused run review, review decisions, and live repo state.
- `Delivery`: task finalization, published-result actions, and lineage history.
- `Advanced`: runtime controls, session metadata, export actions, and slash studio.

Behavior notes:
- Keep the main thread readable; do not duplicate daemon/runtime warnings in both the shell and the chat center pane.
- Shrink the center header into a top bar. Long orchestration prose belongs in the rail, not above the transcript.
- The composer must remain pinned to the bottom edge of the chat workspace; it should never appear as a middle-of-page card.
- Use native split-view resizing for multi-pane workspaces so users can drag pane boundaries with the pointer instead of being locked to fixed column widths.
- Treat task text, warnings, and receipts as copyable by default wherever the UI is presenting durable information instead of a transient button label.
- Favor the smallest clarifying scaffold over a large prompt gallery or always-visible REPL surface.

Loading states:
- Message streaming indicator.
- Session list lazy load spinner.

Empty states:
- “No chats yet. Start a chat to create your first session.”

Error states:
- Streaming failed: “Response stream interrupted. You can retry from last message.”
- Tool failure card with actionable error snippet.
- Daemon offline banner.

Edge cases:
- Session missing after relaunch.
- Tool-call payload too large (truncate + copy raw JSON action).
- Draft thread retained locally until first persisted response binds a real session id.
- Focused run exists but patch evidence references a file that is no longer present in the workspace.

Keyboard shortcuts relevant:
- `⌘N` new chat, `↩` send composer, `⌘⇧P` pin latest assistant item to context pack.

---

## 4) Search
Purpose:
- Run unified retrieval across docs/chats/decisions/events/runs and promote useful results into reusable context.

Primary actions:
- Query and refine retrieval sources.
- Open the selected result in its native workspace.
- Promote a result into a context pack or brief workflow.

Inputs/filters:
- Query text.
- Source type toggles.

Data shown (ordered):
- Left discovery rail: retrieval metrics, source filters, and library workflows.
- Center workspace: query composer, refresh/error state, and result cards.
- Right inspector rail: selected result metadata, confidence/source context, and promote/open actions.

Loading states:
- Refresh/searching state in the workspace header.

Empty states:
- “No results yet” / “No results match the active filters.”

Error states:
- Inline warning banner when retrieval falls back or search refresh fails.

Edge cases:
- Result item deleted between list and open.
- Mixed-source relevance ties.
- A selected result may remain valid while current filters hide it.

Keyboard shortcuts relevant:
- `⌘F` focus search, `↩` open selected, `⌘⇧N` continue in Terminal.

---

## 5) Context Packs
Purpose:
- Build and maintain reusable, auditable context bundles without leaving the desktop workspace.

Primary actions:
- Create/import/export packs.
- Rename a pack, add placeholder items, remove items, and inspect annotations.
- Launch adjacent research/brief workflows from the selected pack.

Inputs/filters:
- Pack rail selection.
- Item selection within the active pack.

Data shown (ordered):
- Left pack rail: pack inventory, bundle metrics, and create/import actions.
- Center workspace: selected pack header, metadata editor, actions, and item list.
- Right compile rail: pack health summary, selected item detail, export path, and research workflows.

Loading states:
- Pack rail refresh state and empty workspace placeholder.

Empty states:
- “No context packs yet. Pin content from Search or create a new pack here to start.”

Error states:
- Inline warning banner when pack data cannot be refreshed from the store.

Edge cases:
- Item references missing/deleted.
- Imported packs may arrive empty and need enrichment before use.

Keyboard shortcuts relevant:
- `⌘S` save pack name, `⌘E` export selected pack, `⌘⇧N` continue in Terminal.

---

## 6) Runs & Traces
Purpose:
- Supervise active work, debug failures, and branch into recovery from the same workspace.
- Treat long-running work as slow AI: show the run contract, conceptual breadcrumbs, reboarding summary, and salvage value instead of only low-level logs.

Primary actions:
- Open run details, inspect trace events, tool calls, changed files, artifacts, and payload diffs.
- Promote a run as the active execution focus.
- Trigger derived recovery actions or operational workflows.
- Jump from a run into repo review with file open/reveal, diff copy, and explicit accept/reject/commit handoff.
- Manage staged and unstaged repo state for reviewed files directly from the run workspace.
- Record run-level finalization state and the final delivery summary without leaving the run workspace.
- Publish delivered run results back into the shell as versioned artifacts that preserve prior generations.
- Inspect and reopen prior published result generations for the same run lineage without leaving Runs.
- Copy a stable published-result deep link for the selected delivered result generation.
- Open or copy the published result's artifact directory directly from the delivery rail.
- Open or copy the exported markdown result brief from the delivery rail.
- Open or copy the exported result manifest from the same package surface.

Inputs/filters:
- Run rail selection.
- Detail tab selection.

Data shown (ordered):
- Active-work rail: running/failed/automation summary cards and recent runs.
- Run workspace: status header, explicit run contract, conceptual breadcrumbs, timeline/tool-call/code-review/artifact/diff views, active-run actions.
- Recovery rail: resumption summary, salvage value, metadata, code-review decision actions, live repo state, task delivery summary, replay/resume/rerun actions, selected event payload, operational workflows.

Loading states:
- Queue refresh state and detail placeholder.

Empty states:
- “No runs yet. Execute a command from Command Runner to populate runs.”

Error states:
- Trace missing: “Run exists but trace details are unavailable.”

Edge cases:
- Partial trace with missing tool metadata.
- Patch evidence exists but the changed file is no longer present in the workspace.
- Canceled run with residual subprocess output.
- Run detail present before trace events are available.

Keyboard shortcuts relevant:
- `⌘R` rerun selected preset/command, `⌘.` cancel active run.

## 7) Agent Home
Purpose:
- Surface the current shell posture through three explicit AI UX layers: intent capture, orchestration, and correction/recovery.

Primary actions:
- Start a new chat from an intent scaffold or open Terminal.
- Reopen recent conversations.
- Reopen published task results from prior delivered runs.
- Jump into approvals, runs, or schema-derived workflows.

Data shown (ordered):
- Hero panel: mode, daemon/provider posture, workspace path, quick actions, and an explicit delegation digest.
- Start-work surface: compact intent scaffolds plus visible memory signals for recent threads, context packs, and delivered receipts.
- Active-work surface: current contract, verification guidance, deliberate friction, approval queue, and active work.
- Trust surface: effective permission/approval mode, privacy posture, provider-key source counts, local data roots, network/connector/MCP exposure, audit findings, and permission action classes.
- Recent-threads surface: reopen useful conversations without restating context.
- Correct-and-recover surface: Terminal, Runs, Search, Context Packs, schema-derived workflows, and only the latest receipts rather than a large delivery wall.
- Delivered results should expose the exported result brief as a reusable handoff artifact from Home and the command center.
- The command center should treat published results as package-backed artifacts, including brief and manifest export paths.
- Published results should also be discoverable from the command center and resolve through `secondbrain://results/<resultId>` links.
- Operational pulse for approvals and recent runs.

---

## 7) Approvals Inbox
Purpose:
- Gate blocked side effects with explicit user intent and keep operational follow-up close at hand.

Primary actions:
- Approve once, deny, optionally persist allow/deny policy.
- Add a local decision note.
- Open the attached command in Terminal when available.
- Jump into operational workflows that address the underlying issue.

Inputs/filters:
- Inbox rail selection.
- Policy scope, persist toggle, and decision note.

Data shown (ordered):
- Blocked-work rail: pending/high-risk/runnable summary cards and inbox rows.
- Decision workspace: approval header, decision guide, recovery context, impact preview, diff, resolution controls.
- Decision rail: clarification prompts, metadata, runnable command context, clipboard actions, operational workflows.

Behavior notes:
- Lead with “why now”, uncertainty, and blast-radius clarification before raw metadata.
- Treat denial or “inspect in Terminal first” as a normal safe-default path for underspecified high-risk requests.

Loading states:
- Inbox refresh state and detail placeholder.

Empty states:
- “No pending approvals. You’re clear to proceed.”

Error states:
- Already resolved request: “This approval was already resolved by another action.”

Edge cases:
- Approval payload missing preview data.
- Pattern mismatch when replaying command with stale request id.
- Runnable command unavailable even though the request originated from a tool action.

Keyboard shortcuts relevant:
- `⌘↩` approve, `⌘⌫` deny, `⌘L` copy deep link.

---

## 8) Operations
Purpose:
- Operate the automation and integration fleet from a shared control room with direct remediation paths.

Primary actions:
- Run now, pause/resume/delete automation and inspect run history.
- Sync/test integrations, inspect details, and review recent failures.
- Open Terminal workflows when remediation requires CLI context.

Inputs/filters:
- Fleet picker: automations or integrations.
- Row selection within the active fleet.

Data shown (ordered):
- Left rail: control-room summary metrics, refresh actions, and the selected fleet list.
- Center workspace: selected automation or integration header, overview metadata, direct actions, and recent runs.
- Right rail: fleet health summary, selected item context, and surfaced recovery/supervision workflows.

Loading states:
- Fleet list skeleton and empty workspace placeholder.

Empty states:
- “No automations configured” / “No integrations configured” with Terminal as the creation fallback.

Error states:
- Inline warning banner when the fleet cannot be refreshed from the local daemon/store.

Edge cases:
- Automation was deleted or disabled from another surface while selected.
- Integration supports only CLI remediation for deeper recovery paths.
- Missed runs while daemon was offline.

Keyboard shortcuts relevant:
- `⌘⇧N` open a new operation flow in Terminal, `⌘R` refresh the control room.

---

## 9) Memory
Purpose:
- Inspect and govern working, episodic, event, and long-term memory from a dedicated workspace.

Primary actions:
- Review entries by tier, including episodic events that were previously hidden.
- Forget a working or long-term item when direct mutation is supported.
- Redact a long-term memory entry.
- Open Terminal workflows for deeper memory inspection or repair.

Inputs/filters:
- Tiered rail selection across working memory, episodes, episodic events, and long-term memory.
- Entry selection inside the active memory rail.

Data shown (ordered):
- Left rail: memory summary metrics, refresh actions, and four tiered memory sections.
- Center workspace: selected entry header, full detail, metadata, and governed actions.
- Right rail: governance summary, selected entry policy context, and surfaced memory workflows.

Loading states:
- Rail refresh/loading state and empty workspace placeholder.

Empty states:
- “No memory available” when the store has no working or durable entries yet.

Error states:
- Inline warning banner when the memory snapshot cannot be refreshed from the local daemon/store.

Edge cases:
- Entry removed between list load and action.
- Working memory item identified by session/type/key rather than memory id.
- Episodes and events are inspection-first and may require Terminal remediation instead of direct mutation.

Keyboard shortcuts relevant:
- `⌘R` refresh memory workspace, `⌘⇧N` open memory workflows in Terminal.

---

## 10) Settings
Purpose:
- Act as the runtime control plane for daemon health, workspace state, provider/model settings, and environment overrides.

Primary actions:
- Change workspace.
- Switch between MOCK and LIVE mode.
- Configure daemon URL/token/python path, check connectivity, load token, and start/stop daemon.
- Manage provider/model defaults and runtime environment overrides.
- Launch recovery actions and adjacent operator workflows.

Inputs/filters:
- Workspace path, runtime mode, provider/model selection, daemon values, and environment override fields.

Data shown (ordered):
- Left control rail: runtime metrics, workspace/mode controls, and settings workflows.
- Center workspace: chat runtime controls, daemon control, environment overrides, and service diagnostics detail.
- Right recovery rail: health summary, recommended recovery actions, and runtime references such as support path and start command.

Loading states:
- Refresh state for connectivity/model discovery and daemon check actions.

Empty states:
- Not applicable.

Error states:
- Inline diagnostic warnings for daemon auth/connectivity failure or schema drift.

Edge cases:
- Token present but expired/rotated.
- Workspace permission revoked.
- Daemon responds on the configured port while auth still fails.

Keyboard shortcuts relevant:
- `⌘,` open settings, `⌘S` commit the active text field, `⌘⇧N` continue with Terminal remediation.

---

## 11) Terminal (Generic Parity Layer)
Purpose:
- Guarantee a desktop execution path for every CLI command and flag while still feeling like a focused agent workspace.

Primary actions:
- Start from a workflow, preset, or capability shortcut.
- Browse command library from schema only when exact CLI control is needed.
- Compose args/flags in structured mode.
- Switch to shell mode and run raw commands.
- Save and re-open presets from the side rail.

Inputs/filters:
- Navigator section (`Start`, `Library`, `Recovery`), command search, mode toggle, structured fields/raw command text.

Data shown (ordered):
- Left rail: progressive disclosure instead of permanently visible rails.
- `Start`: recent presets, capability shortcuts, and suggested workflows.
- `Library`: full schema-derived command library with search.
- `Recovery`: diagnostics, pending approvals, and execution recovery context.
- Center pane: command metadata, structured editor or shell draft, validation, and command preview.
- Right pane: live console, runtime status, pending approvals, and execution history.

Behavior notes:
- The default Terminal posture should answer “how do I start?” before it answers “how does the entire CLI surface work?”
- Diagnostics and approvals should stay available but should not dominate the workspace until recovery is actually needed.

Loading states:
- Command metadata loading from schema.
- Console stream state (running/complete/canceling).

Empty states:
- “Start from a workflow, preset, or command.”

Error states:
- Command failed (non-zero exit) with stderr panel.
- Schema mismatch warning if command no longer exists.

Edge cases:
- Command supports repeated flags.
- Very long output (virtualized log tail + export full log).

Keyboard shortcuts relevant:
- `⌘K` open palette, `⌘R` run last command, `⌘.` cancel active run.
