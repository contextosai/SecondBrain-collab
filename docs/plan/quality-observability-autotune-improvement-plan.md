# Quality Observability Autotune Improvement Plan

Status: proposed
Date: 2026-04-25
Component scope: `brain/obs/`, `brain/quality/`, `brain/eval/`, `brain/evals/`, `brain/simulations/`, `brain/improvement/`, `brain/autotune/`

## Current Baseline

SecondBrain already records traces, observation envelopes, session events, tool
calls, quality summaries, eval runs, simulations, conversation improvement
records, and autotune state. The next improvement is not more raw telemetry. It
is clearer linkage between a run, its evidence, its evaluation, and the change
that improved it.

## Goals

- connect runtime observations to quality and improvement records
- make regressions easy to reproduce offline
- keep autotune constrained and auditable
- expose quality state in operator-friendly summaries

## Phase 1 - Run Correlation Keys

- Standardize run IDs, trace IDs, session IDs, turn IDs, quality run IDs, and
  autotune run IDs in summaries.
- Add helpers to jump from a session or trace to related quality/eval/autotune
  records where links exist.

Verification:

- `pytest -q tests -k "trace or quality or autotune"`
- `sb traces --help`
- `sb quality --help`

## Phase 2 - Replay Case Promotion

- Define when a failure should become a replay case, eval case, or improvement
  case.
- Add commands or docs that promote a failed run into the right artifact without
  requiring manual SQL.
- Keep private/local data redaction explicit.

Verification:

- `pytest -q tests -k "replay or improvement or eval"`

## Phase 3 - Autotune Guardrails

- Document lane constraints, promotion gates, rollback expectations, and pause
  behavior.
- Add tests for "do not promote" cases: noisy metrics, missing baseline,
  failing smoke, and policy pause.
- Persist each candidate's full experience as a queryable filesystem artifact:
  source snapshots, score summaries, proposal metadata, diffs, and per-case
  traces. Mutation planners should receive compact summaries from recent runs,
  failures, and the quality/cost frontier instead of only scalar history.
- Extend autotune beyond prompt/retrieval lanes with `antahkarana_loop`: a
  full cognitive-loop lane that mutates only the bounded Antahkarana tuning
  overlay and evaluates layer outcomes, safety blocks, low-signal deferrals, and
  trace payload/residue completeness.

Verification:

- `pytest -q tests -k "autotune"`
- `sb autotune --help`
- `sb autotune experience context repl_prompt --json`
- `sb autotune bench antahkarana_loop --pack smoke --json`

## Phase 4 - Operator Quality Dashboard

- Add or refine UI summaries for recent failures, flaky cases, best candidates,
  blocked promotions, and stale suites.
- Ensure summaries come from structured stores rather than parsing logs.

Verification:

- `pytest -q tests/infra/test_*serve*.py`
- `npm run test` in `serve-ui/`

## Non-Goals

- External observability SaaS dependency
- Fully automatic prompt/model promotion without review gates
- Live provider tests by default

## Done Means

- a failed run can become a replayable case
- quality records link back to runtime evidence
- autotune promotions are auditable
- operator UI shows actionable quality state
