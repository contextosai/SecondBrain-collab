# Information Architecture

## 1) Global Navigation Model
Left sidebar (persistent):
1. Agent
2. Chats
3. Terminal
4. Approvals
5. Runs
6. Operations
7. Workforces
8. Search
9. Content
10. Context Packs
11. Memory
12. Settings

Top toolbar:
- Global search / command palette trigger.
- Active run indicator + run drawer toggle.
- Operator pulse summarizing daemon health, blocked work, active runs, and recovery posture.

Bottom drawer:
- Unified Run Drawer for currently active/last active runs.

## 2) Canonical Entity Types
- `chat_session`, `chat_message`
- `search_result` (docs/chats/decisions/events)
- `context_pack`, `context_pack_version`
- `run`, `trace`, `trace_event`, `tool_call`
- `approval_request`, `approval_decision`
- `decision_record`
- `automation_preset`, `automation_schedule`, `automation_run`
- `integration`, `integration_run`
- `memory_entry`
- `cli_command`, `cli_preset`

## 3) Stable ID and Deep-Link Scheme
Local deep link format:
- `secondbrain://chat/<session_id>`
- `secondbrain://message/<message_id>`
- `secondbrain://item/<item_id>`
- `secondbrain://run/<run_id>`
- `secondbrain://trace/<trace_id>`
- `secondbrain://approval/<request_id>`
- `secondbrain://pack/<pack_id>`
- `secondbrain://command/<url-encoded-command-path>`

Behavior:
- Opening a link routes to matching section and preselects entity.
- If entity not found, show non-blocking error with troubleshooting action.

## 4) Screen Topology (Pane Patterns)
### Agent
- Single agent workspace canvas with recent conversations, launchpad workflows, and operational pulse.

### Chat
- 3-pane layout:
  - left: conversation rail with draft state, recent sessions, and active thread summary
  - center: conversation workspace with runtime header, message timeline, trace deck, and composer
  - right: operator rail for runtime controls, workflow shortcuts, and slash-command studio

### Search
- 3-pane layout:
  - left: discovery rail with source filters, summary metrics, and research workflows
  - center: search workspace with query controls and result cards
  - right: inspector rail for selected result context and pack/brief actions

### Context Packs
- 3-pane layout:
  - left: pack rail with bundle inventory and import/create actions
  - center: pack workspace with metadata, item editing, and export actions
  - right: compile rail for pack health, selected item detail, and research workflows

### Content
- 3-pane layout:
  - left: allowlisted source-artifact rail for skills, prompt specs, and markdown templates
  - center: CodeMirror source editor with dirty state, validation gate, and save controls
  - right: validation, preview, git diff, and file history rail with explicit version creation

### Runs
- 3-pane layout:
  - left: active-work rail with run summaries and queue
  - center: run workspace with status header, trace views, artifacts, and diff tabs
  - right: recovery rail with replay actions, metadata, and selected event payload

### Approvals
- 3-pane layout:
  - left: blocked-work rail with approval summaries and inbox
  - center: decision workspace with impact preview and resolve controls
  - right: decision rail for metadata, runnable command context, and follow-up workflows

### Operations
- 3-pane layout:
  - left: control-room rail with automation/integration fleet, summary metrics, and refresh/terminal actions
  - center: selected automation or integration workspace with overview, direct actions, and recent runs
  - right: operations rail for fleet health, current context, and recommended recovery workflows

### Workforces
- 3-pane layout:
  - left: workforce catalog grouped by tag/source with search and schedule filters
  - center: selected workforce workspace with overview, runs, proposals, lessons, and spec tabs
  - right: review-first control rail for scoped dry runs, schedule deploy, enablement, and proposal review
- New workforce authoring opens as a guided full-width drawer that saves validated local overlays under `~/.secondbrain/workforces/`.

### Memory
- 3-pane layout:
  - left: memory rail with four tiers, summary metrics, and refresh/terminal actions
  - center: selected memory workspace with detail, metadata, and governed actions
  - right: governance rail for policy context, tier health, and memory workflows

### Settings
- 3-pane layout:
  - left: control rail with runtime posture, workspace/mode controls, and settings workflows
  - center: settings workspace for provider/model, daemon control, overrides, and diagnostics
  - right: recovery rail with health summaries, repair actions, and runtime references

### Terminal
- split vertically:
  - top: command selection/form/raw editor
  - bottom: streaming console output and run metadata

## 5) Cross-Cutting Entry Points
- Command Palette (⌘K): quick actions, recovery, commands, workflows, and entities.
- Shared app routing: command center results, deep links, and cross-surface actions resolve through the same route contract so opening one entity clears stale focus from others.
- Entity surfaces expose copyable canonical links for chats, runs, approvals, packs, and search results so operators can hand off exact state without leaving the app.
- Global search (⌘F): opens Search with the query field focused, preserving or injecting a query when the shell or deep links hand one off.
- Run Drawer: visible from every section.
- Approval banner: appears globally when pending approvals > 0.
- Global banner space is reserved for degraded runtime state; healthy/mock posture is folded into the operator pulse instead of occupying persistent banner chrome.
- Workspace-level degraded notices reuse one shared operator notice card across Search, Packs, Approvals, Runs, Operations, and Memory so retry and recovery posture stays consistent after live-store failures.

## 6) Data Source Mapping
- `/cli/schema` -> command library + form metadata.
- `/cli/run` -> execution output + run creation hooks.
- `/chat/sessions`, `/chat/send` -> chat surfaces, with persisted per-turn summaries for cognition, tools, approvals, and context.
- `/search`, `/items/{id}`, `/knowledge/convert` -> retrieval, preview, and one-click conversion into memory/wiki/tasks/decision notes.
- `/content/artifacts*` -> allowlisted SKILL.md, prompt spec, and template editing with validation and git-backed versioning.
- `/runs`, `/runs/{id}`, `/traces/{id}` -> observability pages.
- `/approvals` + approve/deny endpoints -> inbox.
- `/automations`, `/automations/{id}` -> operations / automation supervision.
- `/workforces*` -> review-first workforce catalog, runs, proposals, lessons, and local overlay authoring.
- `/integrations`, `/integrations/{id}` -> operations / integration supervision.
- `/memory/*` -> first-class memory inspection and governed actions.

## 7) Information Hierarchy Priority
1. Safety and status (approvals, active runs, failures)
2. Actionability (run commands, open entity, continue session)
3. Explanation (trace details, rationale, diffs)
4. Configuration (policies, providers, paths)
