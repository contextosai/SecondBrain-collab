# Developer Experience Docs Improvement Plan

Status: implemented
Date: 2026-04-25
Component scope: `docs/`, `brain/codebase/`, `brain/ui_schema/`, `tools/`, contributor docs, test strategy

Archived: 2026-04-25 after the lifecycle, docs drift, CLI schema workflow, and
component test-entrypoint slices were implemented.

## Current Baseline

The repo has a generated docs index, contributor quickstart, testing strategy,
CLI schema generation, architecture docs, harness docs, UI docs, and layer rules.
The documentation is improving, but plan docs and active docs can drift unless
there is a clear lifecycle.

## Goals

- keep active docs implementation-aligned
- separate completed plans from forward-looking plans
- make CLI/UI schema changes hard to forget
- give contributors small, reliable validation loops

## Phase 1 - Plan Lifecycle Rules

- Document the lifecycle for `docs/plan/`: proposed, active, implemented,
  superseded, archived.
- Move completed or historical plans out of `docs/plan/`.
- Require plan docs to name source packages, tests, and done criteria.

Verification:

- `mkdocs build`
- `sb codebase docs-index --write`

Implementation note: lifecycle rules now live in
`docs/contributor/plan-lifecycle.md`, and `tests/test_plan_docs.py` checks that
active plan docs keep canonical status, component scope, verification commands,
and done criteria.

## Phase 2 - Docs Drift Checks

- Add a docs drift test that detects missing docs index regeneration, missing
  mkdocs nav entries for active plan docs, and stale "current as of" markers
  where possible.
- Keep archive docs excluded from active drift checks.

Verification:

- `pytest -q tests/test_docs_index.py`
- `mkdocs build`

Implementation note: `tests/test_plan_docs.py` now verifies that active plan
docs stay in MkDocs navigation and that committed `docs/INDEX.md` matches the
current docs tree.

## Phase 3 - CLI Schema Workflow

- Add a contributor checklist for CLI changes: command help, docs, UI schema,
  tests, and serve command runner impact.
- Add a smoke test that fails when CLI schema is stale after command changes.

Verification:

- `sb ui-schema --write-default`
- `pytest -q tests -k "ui_schema or cli_schema"`

Implementation note: CLI-change checklist guidance now lives in
`docs/contributor/cli-change-checklist.md`, and
`tests/infra/test_cli_schema_sync.py` exercises the contributor-facing
`sb ui-schema --check` command path in addition to the direct schema snapshot
comparison.

## Phase 4 - Targeted Test Entry Points

- Expand contributor docs with component-specific test loops matching these
  improvement plans.
- Prefer narrow commands first, then `sb dev review` before release work.

Verification:

- `mkdocs build`
- `sb dev --help`

Implementation note: component-specific validation loops now live in
`docs/contributor/component-test-entrypoints.md`, and `tests/test_plan_docs.py`
guards that every active plan is represented there and that plan pytest paths
point at existing test files or directories.

## Non-Goals

- Treating docs as a substitute for tests
- Requiring full-project validation for every small doc-only edit
- Keeping completed implementation plans in active navigation

## Done Means

- active plans are current and actionable
- completed plans are archived or removed
- docs index and mkdocs nav are predictable
- contributors know the right validation loop by component
