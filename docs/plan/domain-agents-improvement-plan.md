# Domain Agents Improvement Plan

Status: proposed
Date: 2026-04-25
Component scope: `brain/data_agent/`, `brain/grounded/`, `brain/meeting/`, `brain/marketing/`, `brain/travel/`, `brain/antahkarana/`, `brain/antahkarana/indriya/`

## Current Baseline

Domain agents provide specialized user surfaces on top of shared runtime
primitives. They should not own separate policy, memory, persistence, or provider
stacks unless there is a strong reason.

Current domain surfaces include data-agent, grounded reasoning, meeting,
marketing, travel, Antahkarana, and Indriya.

## Goals

- keep domain agents aligned with shared runtime contracts
- improve deterministic and offline-safe tests for each domain
- clarify which domain state is durable and where it lives
- make domain-agent outputs easier to inspect and compare

## Phase 1 - Domain Surface Matrix

- Create a matrix for each domain agent: CLI commands, package owner, state DB,
  provider requirement, fallback mode, policy surface, tests, and docs.
- Mark gaps where a domain has code but no active guide, or docs but weak tests.

Verification:

- `make docs`
- `pytest -q tests -k "data_agent or grounded or meeting or marketing or travel or antahkarana"`

## Phase 2 - Shared Runtime Alignment

- Ensure domain agents use shared provider, context, memory, policy, and event
  helpers where possible.
- Avoid direct writes to unrelated domain DBs.
- Add layer-rule exceptions only when documented.

Verification:

- `python tools/check_layers.py`
- `pytest -q tests -k "domain or agent"`

## Phase 3 - Offline Golden Cases

- Add one or more offline golden cases for each domain surface.
- Prefer deterministic providers and fixtures.
- Capture expected structured output, citations/evidence, and state writes.

Verification:

- `pytest -q tests -k "golden or grounded or travel or marketing or meeting"`

## Phase 4 - Domain Output Comparison

- Add lightweight comparison reports for repeated domain-agent runs: input,
  evidence, final output, policy decisions, and quality notes.
- Feed high-value failures into quality/improvement stores.

Verification:

- `pytest -q tests -k "quality or eval or domain"`

## Non-Goals

- Collapsing all domain agents into one generic agent
- Making optional live integrations required
- Changing domain product strategy in this technical plan

## Done Means

- every domain surface has a current owner matrix
- every domain has at least one offline golden test
- shared runtime boundaries are respected
- domain outputs can be compared over time
