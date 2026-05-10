# Autotune

`brain/autotune` is SecondBrain's bounded optimization subsystem.

It is intentionally narrow:

- optimize only explicitly declared lanes
- mutate only explicitly allowed files
- keep evaluators and fixtures deterministic
- preserve every run, diff, metric, and cognitive trace

## Start Here

- Use this README for the architecture and module map.
- Use [`OPERATING.md`](OPERATING.md) when running lanes, debugging reverted
  candidates, adding a lane, or deciding which validation loop to run.
- Use `specs/*.yaml` as the contract source of truth for a lane's mutable files,
  frozen files, evaluator, guardrails, and acceptance policy.
- Use `fixtures/*` and `evaluators/*` together; fixtures define the behavior to
  score, evaluators define how that behavior is measured.

The shortest safe loop for a lane is:

```bash
sb autotune validate <lane>
sb autotune bench <lane> --pack smoke
sb autotune run <lane> --attempts 1 --pack smoke --dry-run
sb autotune experience context <lane>
```

## Current Model

Autotune is now Antahkarana-supervised **and self-directing**.

### Supervision path (per run)

Each candidate attempt is gated through the cognitive stack before any file change is applied:

1. `Prana` checks budget and load.
2. `Manas` prioritizes the lane using benchmark pressure and recent run context.
3. `Buddhi` shapes the current attempt context.
4. `Viveka` reviews the proposed bounded mutation.
5. Deterministic evaluators and ensemble acceptance decide whether a candidate is kept.
6. `Karma`, `Chitta`, and `Atman` persist outcome, lesson, memory, and reflection.

### Self-improvement loop

The system can now identify its own weaknesses and direct improvement runs without manual
lane selection. One cycle covers six steps:

```
1. DIAGNOSE    SelfImprovementPlanner scans four signal sources:
                 - karma_ledger unpurified regrets → high-failure action domains
                 - autotune_runs history           → lanes with high failure rate or plateau
                 - grounded_trajectories           → task families with low reward score
                 - sankalpa_goals                  → active goals with stalled progress
               Returns ranked ImprovementTarget list.

2. SEED        ReplayBridge converts low-score grounded trajectory families into
               mutation hypotheses and injects them into IdeaMemory.

3. GOALS       SelfImprovementOrchestrator registers a Sankalpa goal for each
               top-N improvement target so cycle progress is tracked.

4. META-LEARN  MetaLearner computes per-(lane, strategy) promotion rates from
               run history and stores the winning priors as Chitta procedural
               memories, which inform future strategy selection.

5. EXECUTE     AutotuneRunner.run() is called on the highest-priority lane,
               seeded with the best idea from IdeaMemory and biased toward the
               historically winning mutation strategy.

6. CONSOLIDATE Sankalpa goal progress is advanced (+25%) for any promoted run.
               Karma/Chitta/Atman record the full outcome as usual.
```

This creates a closed feedback loop: poor outcomes surface as regrets → regrets
become improvement targets → autotune targets those lanes → promotions purify
regrets and advance goals → Chitta accumulates procedural knowledge about what
mutation strategies work.

## Core Modules

- `runner.py` — main orchestration loop; builds the Antahkarana supervision path
- `store.py` — SQLite persistence for runs, lane state, benchmark data, health, promotions
- `registry.py` — lane spec loading and evaluator resolution
- `mutation.py` — bounded mutation strategies
- `prompt_mutations.py` — prompt-lane mutation planner (LLM-guided with deterministic fallback)
- `evaluators/` — deterministic lane evaluation
- `health.py` — lane health, pause state, and dependency invalidation
- `reporting.py` — lane, health, and promotion summaries
- `ideas.py` — persistent idea/hypothesis memory
- `meta.py` — cross-lane meta report + `MetaLearner` (strategy priors, Chitta integration)
- `scheduler.py` — `RoundRobinScheduler` and `PriorityScheduler`
- `experience.py` - append-only candidate artifact store for scores, diffs,
  source snapshots, raw traces, manifests, and proposer context
- `trace_summary.py` - compact trace reducer for layer outcomes, tuning signals,
  and failure patterns

Current lane families include prompt (`repl_prompt`), retrieval
(`vault_retrieval`, `memory_retrieval`), the full Antahkarana cognitive loop
(`antahkarana_loop`), and governed superpower workers (`superpower_worker`).
The Antahkarana lane mutates only `brain/antahkarana/tuning.yaml`, then
evaluates Prana/Manas/Buddhi/Viveka/Karma/Chitta/Atman traces, plus Bhava
Monitor safety gates, against deterministic cognitive-loop fixtures. The
superpower-worker lane mutates only `brain/superpowers/worker_policy.yaml` and
scores Claude/Codex routing, approval-mode safety, context composition,
structured-output requirements, and bridge trace completeness with offline
fixtures.

## Lane Contracts

Every lane spec must answer these questions before the runner does any work:

| Spec field | Meaning |
|---|---|
| `mutable_paths` | Files candidate mutations may edit |
| `frozen_paths` | Files that define the evaluator, fixtures, tests, or safety contract |
| `evaluator` | Deterministic scorer registered in `registry.py` |
| `metric` | Primary value and optimization direction |
| `guards` | Non-negotiable contract metrics |
| `acceptance` | Minimum gain, complexity tax, and regression policy |
| `benchmark_packs` | Fixture sets for smoke, core, regression, or confirmation loops |

If a lane cannot make these fields precise, it is not ready for autotune.

### Self-improvement modules (new)

- `self_improve.py` — `SelfImprovementPlanner`: reads all signal sources, returns
  `ImprovementTarget` list sorted by priority
- `replay_bridge.py` — `ReplayBridge`: maps weak grounded trajectory families to
  autotune lane ideas
- `orchestrator.py` — `SelfImprovementOrchestrator`: coordinates the full cycle
  (diagnose → seed → goals → meta-learn → execute → consolidate)

## Data Model

Primary persisted objects:

- `CandidateRun`
- `LaneState` / `LaneReport` / `LaneHealth`
- `BenchmarkCandidate` / `BenchmarkCase`
- `IdeaRecord` — hypotheses queued for future runs

Important fields added by the cognitive/self-improvement layer:

- `trace_id`, `blocked_stage`, `blocked_reason`
- `cognitive_summary` — Prana/Manas/Buddhi/Viveka/Karma outcomes per run
- `StrategyPrior` (in-memory, Chitta-persisted) — promotion rate per (lane, strategy)
- `ImprovementTarget` — ranked diagnostic output from `SelfImprovementPlanner`
- `CycleResult` — full record of one self-improvement cycle

## CLI Surface

Primary commands:

- `sb autotune list`
- `sb autotune validate <lane>`
- `sb autotune bench <lane>`
- `sb autotune run <lane>`
- `sb autotune report <lane>`
- `sb autotune status`
- `sb autotune health`
- `sb autotune meta`
- `sb autotune benchmark ...`
- `sb autotune experience ...`

Meta-Harness-style experience commands:

- `sb autotune experience list <lane>` — list candidate experience directories
- `sb autotune experience show <lane> <run-id>` — show one manifest with score,
  trace, compact trace-summary, source snapshot, proposal, and diff artifact paths
- `sb autotune experience frontier <lane>` — show the current quality/cost
  Pareto frontier from persisted candidate manifests
- `sb autotune experience context <lane>` — render the proposer context injected
  into prompt-lane mutation planning

For Antahkarana-wide checks:

- `sb autotune bench antahkarana_loop --pack smoke` — run a bounded full-loop
  cognitive eval without mutating files
- `sb autotune run antahkarana_loop --pack smoke` — search the safe tuning
  surface for attention, confidence, overload, and salience-weight improvements

For governed Claude/Codex worker checks:

- `sb autotune validate superpower_worker` — verify the worker-policy lane
  contract and evaluator registration
- `sb autotune bench superpower_worker --pack smoke` — score the current worker
  policy without invoking live bridge CLIs
- `sb autotune run superpower_worker --pack smoke` — try bounded policy-only
  mutations and store Meta-Harness-style candidate experience artifacts

Self-improvement commands:

- `sb autotune self-diagnose` — scan all signal sources and show ranked improvement
  targets with rationale and evidence; read-only, no side effects
- `sb autotune meta-learn` — extract strategy priors from run history and optionally
  store them as Chitta procedural memories (`--no-chitta` to skip write)
- `sb autotune improve` — run one full self-improvement cycle
  - `--lane <name>` — pin a specific lane instead of auto-selecting
  - `--max-lanes <n>` — run up to N distinct lanes per cycle (default: 1)
  - `--pack <name>` — benchmark pack for autotune runs (default: smoke)
  - `--ignore-pause` — operator override for temporary lane pause state
  - `--dry-run` — diagnose, seed ideas, and register goals without executing runs
  - `--json` — emit structured JSON output for all three commands

For direct operator intervention, `sb autotune run <lane> --ignore-pause` and
`sb autotune improve --ignore-pause` bypass the temporary lane-health pause
gate. This does not disable the circuit breaker globally; unattended runs still
respect pause state by default.

Legacy compatibility surfaces remain available:

- `sb autotune session ...`
- `sb autotune idea ...`
- `sb autotune promotion ...`
- `sb autotune review ...`

## Safety Guarantees

- only `mutable_paths` declared in the lane spec may be edited
- `Viveka` may block unsafe or over-broad proposals before apply
- deterministic evaluators remain the acceptance authority
- every candidate run writes a queryable experience directory with source
  snapshots, scores, proposal metadata, diffs, and per-case traces when
  available; Antahkarana traces include layer payload and residue details so
  planners can inspect why impulses were accepted, deferred, or blocked; each
  run also writes `trace_summary.json` with layer outcome counts, tuning
  signals, and failure patterns for compact proposer context; mutation planners
  receive compact summaries from that history
- kept runs must pass a promotion gate before a `PromotionBundle` is created;
  the gate blocks missing baselines, judge disagreement without passed
  confirmation, explicit failed smoke evidence, and paused or invalidated lanes
- git worktrees or temp copies isolate each attempt
- accepted changes are preserved as candidate branches, never auto-merged
- `SelfImprovementOrchestrator` only runs lanes that exist in the registry; unknown
  lanes are skipped and recorded as errors in `CycleResult.errors`
- `--dry-run` provides a safe inspection path with no git mutations

## Prompt Mutation Notes

Prompt mutation is bounded to the mutable prompt YAML.

When an LLM provider is available, prompt mutation uses the bundled prompt:

- `antahkarana.autotune.prompt_mutation`

That planner returns a structured edit plan applied by deterministic helpers. If no
provider is available, the fallback uses failure-aware deterministic variants.

## Testing

```bash
# Self-improvement subsystem (37 tests)
.venv/bin/python -m pytest tests/autotune/test_self_improve.py -v

# Full autotune suite
.venv/bin/python -m pytest tests/autotune/ -q

# Lint
uv run ruff check brain/autotune
```

If CLI help changes, refresh:

- `brain/ui_schema/cli_schema.json` via `sb ui-schema --write-default`
