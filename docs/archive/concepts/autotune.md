# Autotune

SecondBrain autotune is a constrained optimization loop for specific, bounded surfaces such as retrieval weights and prompt files. It is not unrestricted self-editing.

The current runtime is Antahkarana-supervised: `Prana` gates energy and budget, `Manas` prioritizes work using benchmark pressure, `Buddhi` shapes bounded hypothesis ordering, `Viveka` blocks unsafe proposals before mutation, and `Karma`/`Atman` record lessons and reflection for each run.

This page is the remaining active overview for autotune after older phase notes and one-pager material were removed.

## Why

Autotune exists to improve measurable behavior without opening the whole repo to mutation. The subsystem keeps evaluators, fixtures, schemas, and runner logic frozen while allowing only explicitly listed mutable files for each lane.

## Architecture

- `brain/autotune/registry.py`
  - loads YAML lane specs
- `brain/autotune/mutation.py`
  - proposes and applies one bounded candidate change per attempt
- `brain/autotune/evaluators/`
  - runs deterministic, local-only evals
- `brain/autotune/judge.py`
  - computes effective gain, guardrail checks, and acceptance
- `brain/autotune/gitops.py`
  - manages worktrees, candidate commits, and cleanup
- `brain/autotune/store.py`
  - persists runs and lane state in SQLite plus JSON artifacts
- `brain/autotune/reporting.py`
  - builds terminal and JSON summaries
- `brain/antahkarana/*`
  - supervises budget, prioritization, safety, trace persistence, and reflection

## Safety Model

- Evaluators and fixtures are frozen.
- Only `mutable_paths` may change.
- Each attempt proposes one candidate idea.
- Each attempt also produces an Antahkarana trace and cognitive summary.
- Every run is recorded with metrics and diffs.
- A candidate is accepted only if:
  - effective primary gain meets the minimum threshold
  - guardrails do not regress past their thresholds
  - changed files stay within the mutable allowlist
- Non-dry-run execution requires a clean git worktree.
- Accepted candidates are preserved as explicit `autotune/<lane>/cand-<run_id>` branches.
- No candidate is auto-merged into the current branch.

## Lane Spec Format

Lane specs live under `brain/autotune/specs/*.yaml`.

Required fields:

- `name`
- `kind`
- `mutable_paths`
- `frozen_paths`
- `evaluator`
- `budget`
- `metric`
- `guards`
- `acceptance`
- `rollback`
- `enabled`

## Current MVP Lane

`vault_retrieval`

- Mutable surface: `brain/retrieve/profile.yaml`
- Evaluator: deterministic `ndcg_at_5` over a fixed retrieval fixture corpus
- Guards:
  - `p95_latency_ms`
  - `error_rate`

The runtime retrieval stack reads this bounded override file through
`brain/retrieve/profile.py` and `brain/cli/_factory.py`.

## CLI

- `sb autotune list`
- `sb autotune validate <lane>`
- `sb autotune run <lane> [--attempts N] [--dry-run] [--resume] [--idea "..."]`
- `sb autotune report <lane> [--last N] [--json]`
- `sb autotune diff <run_id>`
- `sb autotune bench <lane>`
- `sb autotune status`
- `sb autotune health`
- `sb autotune benchmark ...`

Legacy compatibility surfaces remain available but are no longer the architectural center:

- `sb autotune session ...`
- `sb autotune idea ...`
- `sb autotune promotion ...`
- `sb autotune review ...`

## Acceptance Logic

For each attempt:

1. Evaluate the baseline.
2. Apply one bounded mutation.
3. Evaluate the candidate.
4. Compute:

`effective_gain = raw_primary_gain - complexity_penalty`

Complexity penalty currently combines:

- files touched
- lines added

The candidate is kept only if `effective_gain >= min_primary_gain` and no required guard fails.

## Rollback

- Dry-run:
  - candidate changes live only in a temporary copy
- Non-dry-run:
  - candidate changes happen in a detached git worktree
  - rejected candidates are discarded by removing the worktree
  - accepted candidates are preserved as named branches pointing at the candidate commit

## Persistence

SQLite tables:

- `autotune_runs`
- `autotune_lane_state`
- existing benchmark / health / promotion tables remain readable
- new run writes include Antahkarana-linked trace and cognitive summary fields

Artifact files under:

- `state/artifacts/autotune/<lane>/runs/<run_id>.json`
- `state/artifacts/autotune/<lane>/reports/latest.json`

## Adding A New Lane

1. Add a frozen evaluator under `brain/autotune/evaluators/`.
2. Add a YAML lane spec under `brain/autotune/specs/`.
3. Define a narrow mutable surface.
4. Add a deterministic fixture suite.
5. Register the evaluator name in `brain/autotune/registry.py`.
6. Add tests for validation, acceptance, persistence, and CLI coverage.
