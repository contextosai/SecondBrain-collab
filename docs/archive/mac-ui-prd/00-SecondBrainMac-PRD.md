# SecondBrain for Mac — Product Requirements Document

## 1) Product Summary
SecondBrain for Mac is a local-first macOS command center for running and supervising the full `sb` CLI. It provides:
- A Codex-style agent workspace as the primary landing surface, with dedicated views for Chats, Terminal, Approvals, Runs, Operations, Search, Context Packs, and Memory.
- A schema-driven Command Palette + Generic Command Runner that guarantees coverage of the entire CLI surface.
- Schema/version drift detection against `/version` and `/cli/schema`, with CLI fallback kept available when structured transport is stale or unavailable.
- Observability-first run tracking so users can inspect what happened, why, and with what side effects.

The CLI remains the source of truth. The app is a thin client over local daemon APIs (`sb serve`) with CLI fallback.

## 2) Problem
Current `sb` usage is CLI-centric and powerful but fragmented for:
- Multi-step task supervision across runs, traces, approvals, and artifacts.
- Visual review of long-running execution and side effects.
- Discoverability of the growing command surface and nested flags.

## 3) Goals
1. 100% CLI parity with minimal drift.
2. Local-first by default; no cloud dependency required for shell UX.
3. Trustable execution: approval gates, previews/diffs, decision/audit trails.
4. Fast command-centric interaction: keyboard-first, command palette first.

## 4) Non-Goals
- Re-implementing core business logic in Swift.
- Replacing `sb` CLI internals.
- Cloud control-plane dependency for app functionality.

## 5) Primary Users
- Power users who already use `sb` and need visual observability.
- Operators who monitor automations, approvals, and run health.
- Analysts/researchers who move between search, chat, and reusable context packs.

## 6) Repo-Derived Constraints and Inputs
### CLI
- Source of truth is recursive CLI help + generated schema (`brain/ui_schema/cli_schema.json`).
- Current command inventory from schema: 219 commands, 34 groups.
- CI parity guard exists via `tests/infra/test_cli_schema_sync.py`.

### Stores / Runtime Data
- Chat sessions: `brain/chat/session_store.py` and chat tables (`chat_sessions`, `chat_messages`, `session_events`).
- Event lineage: `brain/state/event_log.py`, `events` table.
- Decision catalog: `decision_catalog` table + `brain/decisions/catalog.py`.
- Run/trace persistence: `brain/obs/trace_store.py`, `decision_traces` table.
- Approvals:
  - Runtime approval records: `approval_records`.
  - Pending/interactive approvals: `approval_requests` via `brain/agent_runtime/policy.py`.
- Context packs: `brain/context_packs/*`.

### Governance / Approval Constructs
- Approval policy modes and request lifecycle are implemented in runtime policy.
- Side-effecting actions can be approval-gated, with explicit approve/deny records.

## 7) Core Product Principles
- Local-first: daemon bound to localhost only.
- Parity-first: UI schema and command runner are mandatory parity layer.
- Observability-first: timeline, tool calls, artifacts, approvals, decision records.
- Safe-by-default: side-effect actions route through approval inbox unless user policy allows otherwise.

## 8) Feature Scope
## 8.1 Must Have
- Onboarding (workspace, daemon connection, first-run checklist).
- Agent workspace.
- Chat with session list + inspector.
- Unified search.
- Context pack management and run-with-pack flow.
- Runs & traces timeline.
- Approvals inbox.
- Operations workspace for automations, integrations, and health shortcuts.
- Memory inspector with governed mutation actions.
- Settings.
- Command Runner + Command Palette with structured + raw mode.

## 8.2 Should Have
- Presets and favorites for frequent commands.
- Deep-linkable entities by stable IDs.
- Reconnect behavior for long-running commands.

## 8.3 Could Have (Phase 2+)
- Rich diff viewers for structured outputs.
- Advanced policy simulation and approval analytics.
- Rich automation editing UX.

## 9) Functional Requirements
1. Schema ingestion
- App loads `/cli/schema` and renders all commands in palette/runner.
- Structured forms derive arg/flag inputs from schema metadata.

2. Generic execution
- App executes any command via `/cli/run`.
- Streaming output supports long-running tasks.
- Raw mode accepts user-entered `sb ...`.

3. Approval workflow
- Side-effecting commands produce approval requests when policy requires.
- Inbox supports Approve / Deny with policy scope and persisted rule options.
- Resolution writes auditable records.

4. Observability
- Runs and traces expose lifecycle, tool calls, status, latency, artifacts.
- Search and item routes support stable IDs and deep links.

5. Structured operations and memory
- Automations and integrations use daemon-first typed endpoints for list/detail/action flows.
- Memory inspection is first-class and never depends on parsing Rich output.
- CLI JSON fallback is permitted only where commands expose stable machine-readable contracts.

## 10) Non-Functional Requirements
- macOS native patterns (SwiftUI, split view, sheets, command menus).
- Keyboard-first control surface.
- Resilience to daemon downtime (clear fallback messaging).
- Accessibility baseline (VoiceOver labels, focus order, contrast-safe semantics).

## 11) Success Metrics
- CLI coverage: 100% commands visible and runnable from app.
- Time-to-run: user can execute any command in <= 3 interactions from palette.
- Approval clarity: >= 90% test users correctly predict side effects before approve.
- Recovery: app restores last viewed entities + active run context after relaunch.

## 12) Phasing
### Phase 0 — Parity Foundation
- Daemon control UX, onboarding, command palette, generic runner, schema sync alerts.

### Phase 1 — Core Workflows
- Chat, Search, Context Packs, Runs/Traces, Approvals, Operations, Memory, dashboard metrics.

### Phase 2 — Advanced Operations
- Richer operations authoring UX, richer diffing, advanced governance/policy management.

## 13) Risks and Mitigations
- CLI drift: mitigate with schema CI gate + app startup mismatch checks.
- Approval fatigue: add policy presets + “always allow for command/preset” options.
- Long-run reliability: add reconnect semantics and persistent run drawer state.
