# Chat And Sessions Improvement Plan

Status: active
Date: 2026-04-25
Component scope: `brain/chat/`, `brain/serve/chat_runtime.py`, `brain/chat/session_store.py`, `serve-ui/src/pages/ChatPage.tsx`

## Current Baseline

`sb chat` and serve chat share `AgentHarness` but have different presentation
layers. CLI chat owns slash commands, prompt-toolkit behavior, terminal
callbacks, session import/export, file context, and voice toggles. Serve chat
owns SSE streaming, approval resume, UI reduction, and browser rendering.

Sessions are persisted through `SessionStore` and runtime DB tables:
`chat_sessions`, `chat_messages`, `tool_calls`, and `session_events`.

## Goals

- make session history, tool traces, approvals, and diagnostics equally
  inspectable from CLI and UI
- keep slash command behavior and serve-chat settings aligned
- reduce stream contract drift between server and frontend
- improve session recovery and export/import confidence

## Phase 1 - Session Inspection Parity

- Audit `sb sessions show`, serve session detail payloads, and ChatPage session
  panels for mismatched fields.
- Add missing fields for recent tool outcomes, policy decisions, compaction
  warnings, and transport diagnostics where they are already persisted.
- Keep output compact by default and expose verbose/detail modes explicitly.

Verification:

- `pytest -q tests/chat tests/infra/test_*serve*.py`
- `sb sessions show --help`

Implementation note: session detail payloads now include a compact
`inspection` block for recent tool outcomes, policy decisions, context
warnings/compactions, transport diagnostics, and loop warnings. `sb sessions
show` keeps the default view compact and exposes those persisted diagnostics
through `--verbose`; ChatPage uses the same persisted inspection data when no
live stream diagnostics are active.

## Phase 2 - Slash Command Contract

- Generate a small machine-readable inventory of registered slash commands from
  `brain/chat/commands/__init__.py`.
- Use that inventory in docs and tests to prevent help text drift.
- Add targeted tests for commands that mutate runtime settings: `/mode`, `/web`,
  `/topk`, `/think`, `/provider`, `/model`, `/agent`, `/skills`, `/status`.

Verification:

- `pytest -q tests/chat`
- `sb chat --help`

## Phase 3 - Stream Contract Enforcement

- Keep the server list in `STREAM_EVENT_TYPES`.
- Keep the UI list in `HANDLED_EVENT_TYPES`.
- Add a test that diffs the two sets without requiring a browser.
- Ensure every diagnostic event has a stable compact label in the ChatPage
  timeline.

Verification:

- `pytest -q tests/infra/test_*serve*.py tests/chat/test_chat_runtime.py`
- `npm run test` in `serve-ui/`

Implementation note: the stream event set-diff test already lives in
`tests/infra/test_serve_stream_contract.py`; the first implementation slice
also keeps turn lifecycle events visible in the UI timeline with compact labels.

## Phase 4 - Session Portability

- Strengthen JSONL export/import tests for metadata, token estimates, tool
  summaries, and session title handling.
- Add a migration-safe fixture for older JSONL transcripts.
- Document what is and is not included in session export.

Verification:

- `pytest -q tests/chat -k "session or export or import"`

## Non-Goals

- Replacing prompt-toolkit
- Moving all slash commands into the web UI
- Changing the chat database schema unless a field cannot be represented today

## Done Means

- CLI and UI show the same session facts
- stream drift is caught by tests
- slash command help and behavior stay in sync
- session import/export has compatibility coverage
