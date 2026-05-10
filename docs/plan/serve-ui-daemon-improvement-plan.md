# Serve UI Daemon Improvement Plan

Status: proposed
Date: 2026-04-25
Component scope: `brain/serve/`, `serve-ui/`, `brain/daemon/`, `mac/SecondBrainMac/`

## Current Baseline

`sb serve` assembles the local FastAPI daemon, mounts routers, starts workflow
and session automation runtimes, starts the WebSocket hub, and serves the React
operator UI. The optional `sb daemon` process handles periodic local work such
as sweeps, queued tasks, and harness refresh.

The UI already covers cockpit, chat, agent runs, automations, approvals,
knowledge, memory, quality, context packs, superpowers, cognition, CLI runner,
settings, and docs.

## Goals

- make daemon and serve lifecycle state visible in one place
- improve router/API contract coverage
- reduce frontend/backend drift for payload shapes
- make the Mac shell and browser UI rely on the same documented APIs

## Phase 1 - API Contract Inventory

- Generate or document the current serve routes with request/response payload
  ownership.
- Identify payloads that are manually duplicated in TypeScript types.
- Add a small contract test for high-traffic routes: bootstrap, chat, sessions,
  approvals, work, memory, quality, and runs.

Verification:

- `pytest -q tests/infra/test_*serve*.py`
- `npm run test` in `serve-ui/`

## Phase 2 - Runtime Health Surface

- Add a consolidated health payload for serve runtime, background supervisor,
  workflow automation runtime, session automation runtime, WebSocket hub, and
  optional daemon status.
- Render the payload in the operator UI without requiring log inspection.

Verification:

- `pytest -q tests/infra/test_*serve*.py tests/infra/test_daemon.py`
- `npm run test` in `serve-ui/`

## Phase 3 - UI Data-State Hardening

- Add consistent loading, empty, degraded, and error states for pages that depend
  on local state tables.
- Ensure pages degrade cleanly when optional integrations are not configured.
- Keep dark/light theme behavior covered by tests where practical.

Verification:

- `npm run test`
- `npm run build`

## Phase 4 - Mac Shell Alignment

- Audit Mac shell expectations against serve routes and CLI schema.
- Document which APIs are stable enough for the Mac shell and which are UI-only.
- Add a small smoke script for local daemon availability.

Verification:

- `scripts/ui/build_mac.sh` when Mac app code changes
- `make docs`

## Phase 5 - Model-Developer Diagnostics

Bring the CLI-first model-developer diagnostics from
[`model-developer-capability-roadmap.md`](model-developer-capability-roadmap.md)
into the daemon and browser UI.

- [x] Add serve route payloads for context doctor, session runtime event
  timelines, policy simulation, approval ledger, provider matrix/routes,
  replay evidence links, and memory review summary.
- [ ] Add serve route payloads for per-compile context provenance records.
- [x] Render these payloads as an aggregate Diagnostics page, with raw JSON
  collapsed by default.
- [ ] Move the aggregate panels into the relevant Context, Sessions, Approvals,
  Providers, Quality, and Memory pages.
- [ ] Keep branch/recover and replay-create actions behind explicit operator
  controls.
- [x] Add contract tests so the API and UI payloads track the CLI/JSON
  contracts.
- [ ] Add frontend controls for session branch/recover and quality
  replay-create once the read-only diagnostics slice is validated.

Verification:

- `pytest -q tests/infra/test_*serve*.py -k "context or session or policy or approval or provider or quality or memory"`
- `npm run test` in `serve-ui/`
- `npm run build` in `serve-ui/`

## Non-Goals

- Replacing FastAPI
- Replacing the React UI
- Making the optional daemon mandatory

## Done Means

- serve and daemon health are visible from the UI
- route payloads have contract tests
- frontend types track backend payloads
- Mac shell dependencies are explicit
