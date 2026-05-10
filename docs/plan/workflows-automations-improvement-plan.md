# Workflows Automations Improvement Plan

Status: proposed
Date: 2026-04-25
Component scope: `brain/workflows/`, `brain/tasks/`, `brain/work_graph/`, `brain/automations/`, `brain/routines/`, `brain/background_sessions/automations.py`

## Current Baseline

SecondBrain supports task graphs, workflow runs, scheduled routines,
integration-backed automations, workflow automations, and recurring background
sessions. State is spread across work and runtime databases, with serve routers
and CLI command groups exposing different parts of the surface.

## Goals

- clarify the relationship between tasks, workflows, routines, automations, and
  background-session automations
- make run state and retry behavior inspectable
- improve offline-safe tests for schedules and webhooks
- reduce duplicate scheduling code paths

## Phase 1 - Terminology And State Map

- Document each automation/work unit: task graph, workflow run, routine,
  integration automation, workflow automation, session automation, background
  session.
- Map each to owning package, DB tables, CLI commands, serve routers, and UI
  page.
- Add this map to `docs/guides/workflows.md` or a dedicated spec.

Verification:

- `make docs`

## Phase 2 - Run Lifecycle Contract

- Define common lifecycle states for queued, running, awaiting approval, paused,
  retrying, completed, failed, cancelled, and expired where applicable.
- Add adapters from existing stores to a common read model for UI summaries.
- Keep write paths owned by existing stores.

Verification:

- `pytest -q tests -k "workflow or automation or session_automation"`

## Phase 3 - Scheduler Reliability

- Add deterministic tests for interval schedules, cron schedules, missed runs,
  pause/resume, duplicate prevention, and retry budgets.
- Make all tests offline-safe and time-controlled.

Verification:

- `pytest -q tests -k "automation or schedule or routine"`

## Phase 4 - Operator Recovery

- Add CLI/UI actions for retry, pause, resume, inspect last failure, and show
  next scheduled run across automation types where feasible.
- Keep destructive cleanup behind explicit confirmation.

Verification:

- `pytest -q tests/infra/test_*serve*.py tests -k "automation"`
- `npm run test` in `serve-ui/`

## Non-Goals

- Replacing all schedulers with a distributed queue
- Changing integration APIs as part of workflow cleanup
- Making live external integrations required for tests

## Done Means

- users can tell what kind of automation they are looking at
- run lifecycle state is consistent enough for UI summaries
- retry and schedule behavior has deterministic coverage
- recovery actions are discoverable
