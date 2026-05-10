# Agent Runtime Improvement Plan

Status: proposed
Date: 2026-04-25
Component scope: `brain/agent/`, `brain/chat/`, `brain/agent_runtime/`, `brain/background_sessions/`

## Current Baseline

The agent runtime is no longer a single monolith. The current system has:

- `AgentHarness` as the bounded chat-turn executor
- `AgenticRuntime` for Planner -> Executor -> Critic work
- gateway runtime in `brain/agent_runtime/runner.py`
- durable background sessions in `brain/background_sessions/`
- typed tool outcomes, turn budgets, tool scheduling, replay control, reflection,
  artifact offload, and context compaction

The old harness refactor plan is complete enough that it should not remain in
`docs/plan/`. Future work should optimize reliability, shared contracts, and
cross-surface consistency.

## Goals

- make chat, agentic, gateway, and background-session runtime behavior easier to
  reason about as one system
- reduce duplicated runtime policy and callback logic
- keep all tool execution inspectable through one event vocabulary
- improve resumability and recovery for long-running sessions
- preserve long-running agent coherence with compact structured context channels
  instead of unbounded message-history carry-forward

## Phase 1 - Runtime Contract Inventory

- Document the public contracts for `TurnResult`, `ToolOutcome`,
  `BackgroundSessionRecord`, `AgentTurnResult`, and gateway session events.
- Add a compatibility note showing which fields the CLI, serve UI, and tests
  consume.
- Identify fields that are currently duplicated under different names across
  chat, gateway, and background-session flows.

Verification:

- `pytest -q tests/agent tests/infra/test_background_sessions.py`
- `pytest -q tests/infra/test_gateway_runtime.py -k "runtime or session"`

## Phase 2 - Shared Event Vocabulary

- Define a small shared runtime event model for turn start, tool selected, tool
  call, tool outcome, policy decision, checkpoint, final response, and failure.
- Keep `brain/serve/chat_runtime.py::STREAM_EVENT_TYPES` as the serve-chat wire
  contract, but derive new internal event mappings from shared constants.
- Ensure background sessions and gateway sessions can emit equivalent
  checkpoint/state events without bespoke payload drift.
- Carry `AgentContextChannels` on `AgenticRunRecord`: a director-style journal,
  credibility-scored review, and consolidated timeline. This gives durable
  sessions a compact state object to resume from without replaying all messages.

Verification:

- `pytest -q tests/infra/test_*serve*.py tests/infra/test_background_sessions.py`
- `npm run test` in `serve-ui/` for reducer coverage

## Phase 3 - Resume And Recovery Hardening

- Add focused recovery tests for stale background-session heartbeats, expired
  sessions, approval waits, and branch-from-state resume cursors.
- Make final output artifacts and checkpoint summaries consistently available
  through CLI and serve detail payloads.
- Add one operator-facing recovery guide under `docs/guides/`.

Verification:

- `pytest -q tests/infra/test_background_sessions.py`
- `sb sessions start --help`
- `sb sessions show --help`

## Phase 4 - Cross-Surface Smoke Suite

- Add a small smoke suite that runs the same simple request through CLI chat
  print mode, serve chat test helpers, and native background session execution
  using offline providers.
- Assert consistent terminal status, event presence, and persisted session rows.

Verification:

- `pytest -q tests/chat tests/infra/test_*serve*.py tests/infra/test_background_sessions.py`

## Non-Goals

- Rewriting `AgentHarness`
- Replacing `AgenticRuntime`
- Introducing a distributed scheduler
- Changing provider selection semantics

## Done Means

- runtime contracts are documented
- shared event names are explicit
- resume/recovery tests cover the main durable-session paths
- CLI, serve, and background-session flows expose comparable state
