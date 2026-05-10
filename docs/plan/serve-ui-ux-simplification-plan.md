# Serve UI UX Simplification Plan

Status: proposed
Date: 2026-04-26
Component scope: `serve-ui/`, `brain/serve/`, `tests/infra/test_*serve*.py`

## Current Baseline

The operator UI has accumulated too many simultaneous controls on several pages. Dense pages are useful once an operator knows exactly what they need, but the default view should guide one primary workflow and move diagnostics, maintenance, and raw payloads behind progressive disclosure.

## Goals

Use the same information hierarchy on every daemon-backed page:

1. Immediate action queue: blocked approvals, pending reviews, failed runs, or work needing the operator.
2. Primary workspace: one selected item with the minimum context needed to decide or continue.
3. Governance rail: health, provenance, stats, and recovery links.
4. Diagnostics: raw JSON, store stats, traces, and maintenance details inside collapsed panels.

## First Slice

- Approvals: convert the detail pane into a decision workspace with explicit impact, scope, and resolution steps.
- Memory: make pending memory reviews the first-class workflow, add approve/apply/reject actions, and move store stats plus raw memory payloads behind diagnostics.
- Entities: make approval detail readable from the review queue without defaulting to raw JSON.

## Next Slices

- Navigation: reduce sidebar priority to daily operator surfaces and keep lower-frequency tools discoverable through command palette and Utilities.
- Home: collapse secondary metrics into one "needs attention" rail and one "continue work" rail.
- Knowledge and Cognition: move health/debug JSON into governance rails; keep capture/search or current-state inspection as the primary workspace.
- Agent Runs and Quality: share a run detail primitive so recent runs, quality runs, and trace inspection do not repeat competing controls.

Verification:

- `npm run test` in `serve-ui/`
- `npm run build` in `serve-ui/`
- `pytest -q tests/infra/test_*serve*.py`

## Non-Goals

- Replacing the existing Vite/React UI shell
- Changing backend route semantics solely for visual cleanup
- Hiding operator diagnostics that are needed for support or incident response

## Acceptance Criteria

- Each page has one obvious primary action area above the fold.
- Raw JSON is never visible by default on operator-facing pages.
- Pending review flows show impact, provenance, decision controls, and outcome state without switching pages.
- Mobile and narrow desktop layouts stack into queue, workspace, governance in that order.
- Existing deep links continue to select the intended item.

## Done Means

- high-frequency operator pages expose one primary workflow before diagnostics
- raw JSON and maintenance panels are collapsed by default
- pending review flows preserve provenance, impact, decision controls, and outcome state
- responsive layouts keep queue, workspace, and governance areas in a predictable order
