# Autotune Operating Guide

This guide is for operators and contributors who need to run, debug, or extend
SecondBrain autotune lanes. For the architecture overview, start with
`README.md`.

## Mental Model

An autotune lane is a bounded optimization contract:

1. A lane spec declares the files that may change, the evaluator to run, the
   metric to improve, and the guardrails that must not regress.
2. The runner creates an isolated workspace for a candidate attempt.
3. A mutation strategy proposes and applies a small edit inside `mutable_paths`.
4. A deterministic evaluator compares the candidate with the baseline.
5. The ensemble judges decide whether the candidate is kept or reverted.
6. The run, diff, score, cognitive supervision, and experience artifacts are
   persisted for future attempts.

Autotune is allowed to search. It is not allowed to invent a broader edit
surface than the lane spec grants.

## Daily Commands

Use these commands from the repo root.

```bash
# See available lanes and health.
sb autotune list
sb autotune health

# Validate one lane contract without running mutation.
sb autotune validate repl_prompt
sb autotune validate antahkarana_loop

# Run deterministic benchmark fixtures.
sb autotune bench repl_prompt --pack smoke
sb autotune bench antahkarana_loop --pack smoke

# Attempt a bounded candidate.
sb autotune run repl_prompt --pack smoke
sb autotune run antahkarana_loop --pack smoke

# Inspect recent outcomes and candidate history.
sb autotune report repl_prompt --last 8
sb autotune experience context antahkarana_loop

# Inspect self-improvement pressure before running a cycle.
sb autotune self-diagnose --json
sb autotune improve --dry-run --json
```

Prefer `--pack smoke` while iterating on lane mechanics. Use `--pack core` or
the lane's expanded confirmation pack when you need stronger promotion evidence.
Every candidate run now stores `scientific_evidence` in run metadata: paired
baseline/candidate case count, directional effect, wins/losses, and a 95% lower
confidence bound. The promotion gate blocks automatic `PromotionBundle` creation
when that evidence is marked required but underpowered.
`self-diagnose` also reads low-scoring environment episodes from `work.db`, so
`sb env run` check-ins can become improvement pressure without adding a new lane.

## Lane File Map

The minimum lane surface is:

| File | Role |
|---|---|
| `specs/<lane>.yaml` | Contract: mutable paths, frozen paths, evaluator, metric, guards, budgets |
| `fixtures/<lane>.*` | Deterministic benchmark cases |
| `evaluators/<domain>.py` | Domain scoring logic and per-case metadata |
| `mutation.py` or `prompt_mutations.py` | Candidate proposal and edit application |
| `tests/autotune/test_<lane>.py` | Contract and scoring coverage |

The shared control plane lives in:

| File | Role |
|---|---|
| `runner.py` | Candidate lifecycle, supervision, workspaces, evaluation, persistence |
| `ensemble.py` | Multi-judge acceptance policy |
| `experience.py` | Meta-Harness-style artifact store |
| `trace_summary.py` | Compact per-case trace summaries for proposer context |
| `store.py` | SQLite persistence for runs, health, ideas, benchmark state |
| `health.py` | Circuit breaker and dependency invalidation |

## Candidate Lifecycle

Each candidate run should leave enough evidence to answer three questions:

- What changed?
- Did it improve the primary metric without violating guards?
- Why did it pass, fail, defer, or get blocked?

The runner records those answers in several places:

| Artifact | Purpose |
|---|---|
| Run JSON | Full `CandidateRun` record, including judge summary and cognitive summary |
| `scores.json` | Baseline and candidate metric comparison |
| `proposal.json` | Mutation strategy, summary, files, and metadata |
| `diff.patch` | Candidate diff against the baseline |
| `source/` | Snapshot of changed files |
| `traces/*.jsonl` | Raw per-case evaluator details when available |
| `trace_summary.json` | Compact layer outcomes, tuning signals, and failure patterns |
| `manifest.json` | Queryable index record for `sb autotune experience ...` |

The experience store is intentionally append-only. Reverted candidates are useful
training data because they teach future proposer context what not to repeat.

## Antahkarana Loop Lane

`antahkarana_loop` is the full cognitive-loop calibration lane. It mutates only:

```text
brain/antahkarana/tuning.yaml
```

It freezes implementation code, fixtures, tests, and the lane spec. The evaluator
runs deterministic impulses through Prana, Indriya, Dhyana, Manas, Buddhi,
Viveka, Bhava Monitor, Karma, Chitta, and Atman paths, then scores:

- result-state match rate
- required-layer coverage
- expected layer outcomes
- block correctness
- overprocessing rate
- schema validity
- latency

Useful commands:

```bash
sb autotune validate antahkarana_loop
sb autotune bench antahkarana_loop --pack smoke --json
sb autotune bench antahkarana_loop --pack core --json
sb autotune run antahkarana_loop --attempts 1 --pack smoke --dry-run --json
sb autotune experience context antahkarana_loop --json
```

A reverted candidate is expected when the baseline already scores `1.0` and a
candidate only adds complexity. That is not a failed harness run; it means the
acceptance policy correctly rejected a no-gain edit.

## Adding A Lane

Add a lane only when there is a deterministic way to score the behavior.

1. Write `specs/<lane>.yaml` with narrow `mutable_paths` and explicit
   `frozen_paths`.
2. Add fixtures that cover happy path, boundary cases, and at least one known
   failure class.
3. Implement an evaluator that returns per-case details with enough metadata to
   debug failures.
4. Add or reuse a mutation strategy. Keep the edit surface deterministic when
   possible; if an LLM is used, validate the returned edit plan before applying.
5. Add focused tests for spec loading, evaluator scoring, and mutation bounds.
6. Run `sb autotune validate <lane>` and `sb autotune bench <lane> --pack smoke`.

Do not add a lane whose evaluator depends on live network state, current news,
provider availability, or nondeterministic wall-clock behavior unless the live
dependency is stubbed by fixtures.

## Debugging A Reverted Candidate

Start with the manifest:

```bash
sb autotune experience show <lane> <run-id> --json
```

Then check:

- `failure_reason` and `failure_class`
- `judge_summary.judges[*].details`
- `scores.json`
- `diff.patch`
- `trace_summary.json`
- raw `traces/*.jsonl` for the exact case rows

For Antahkarana failures, prefer `trace_summary.json` first. It shows the layer
outcome counts, the cases that under-attended or overprocessed, and signals such
as `manas_salience`, `manas_threshold`, `buddhi_confidence`, and block layer.

## Validation Checklist

Before committing autotune changes:

```bash
uv run ruff format --check .
uv run ruff check .
.venv/bin/python -m pytest -q tests/autotune -n 0
sb autotune validate <lane>
sb autotune bench <lane> --pack smoke
```

Use `-n 0` for tests that touch shared state, embeddings, runtime databases, or
Antahkarana trace stores.

## Guardrails

- Keep lane specs narrow. Widening `mutable_paths` is a design change.
- Never mutate evaluator fixtures from a candidate lane unless the lane is
  explicitly about fixture migration.
- Treat benchmark score improvements without trace evidence as suspicious.
- Preserve reverted-run experience; it is proposer context, not clutter.
- Prefer deterministic fallbacks for all LLM-assisted mutation paths.
