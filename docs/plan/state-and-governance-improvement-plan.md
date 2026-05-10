# State And Governance Improvement Plan

Status: proposed
Date: 2026-04-25
Component scope: `brain/db/`, `brain/state/`, `brain/policies/`, `brain/kernel/`, `brain/orchestrator/`, `brain/security/`

## Current Baseline

The state topology is split across runtime, memory, knowledge, work, travel, and
Antahkarana databases. Governance is implemented through policy bundles,
approval records, kernel permissions, command safety, gateway approvals, and
serve approval routes.

The next work should make the split topology and policy decisions easier to
audit and safer to evolve.

## Goals

- make database ownership clear at table and migration level
- make policy decisions inspectable and reproducible
- reduce schema drift between legacy and split-domain migrations
- keep approval behavior consistent across CLI, serve, gateway, MCP, and
  background sessions

## Phase 1 - State Topology Doctor

- Add a doctor command that validates expected DB files, migration metadata,
  table placement, WAL settings, and split readiness.
- Report legacy tables that should have moved or are duplicated.
- Keep output JSON-first for tests and UI consumption.

Verification:

- `pytest -q tests/infra -k "db or migration or topology"`
- `sb doctor --help`

## Phase 2 - Approval Decision Ledger

- Normalize approval decision payloads across CLI tools, serve chat, gateway,
  MCP, and background sessions.
- Store enough metadata to answer: who requested it, what action pattern was
  approved, why it was required, and which run used it.
- Add a compact `sb approvals` inspection path if one is not already sufficient.

Verification:

- `pytest -q tests -k "approval or policy"`
- `sb gateway --help`

## Phase 3 - Policy Simulation

- Add an offline policy simulator for representative tool calls and command
  effects.
- Use it in tests to prove read-only, local-write, network, destructive, MCP,
  and bridge actions resolve to expected approval modes.

Verification:

- `pytest -q tests -k "policy or command_safety or permissions"`

## Phase 4 - Migration Review Checklist

- Add docs and checks for new migrations: target DB, rollback expectations,
  index rationale, and test fixture.
- Wire the checklist into contributor docs.

Verification:

- `make docs`
- `pytest -q tests/infra/test_requirements_sync.py tests -k "migration"`

## Non-Goals

- Moving to a remote database
- Removing legacy migration support until existing state upgrades are proven
- Broad policy language redesign

## Done Means

- state topology problems are detected locally
- approvals can be audited across surfaces
- policy outcomes can be simulated offline
- new schema changes have a repeatable review path
