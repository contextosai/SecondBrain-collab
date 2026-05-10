# Quality Control Plane

The quality control plane unifies runtime traces, eval suites, grounded trajectories, autotune runs, and conversation improvement reports into one operator surface.

Use it when you need one answer to these questions:

- is the system healthy right now
- what regressed
- which surface is under-covered
- should this change be allowed, degraded, escalated to HITL, or blocked

## Primary Entry Points

Use `sb quality` as the default operator entrypoint:

```bash
sb quality summary
sb quality runs
sb quality show <quality-run-id>
sb quality suites
sb quality replay-cases
sb quality promote-replay <replay-case-id>
sb quality gate --surface all
sb quality harness audit --json
sb quality harness review --role reliability --changed-only --json
sb quality harness scan --changed-only --json
sb quality harness process --json
sb quality harness revalidate --json
sb quality harness enrich --json
sb quality harness status --json
sb quality harness export --format json
sb quality harness gc --last 7d --json
```

The same materialized control-plane data is exposed in `sb serve` at:

- `GET /quality/summary`
- `GET /quality/runs`
- `GET /quality/runs/{quality_run_id}`
- `GET /quality/suites`
- `GET /quality/replay-cases`
- `POST /quality/replay-cases/{case_id}/promote`
- `GET /quality/gates/latest`

The browser UI now prefers the `/quality` route for run health and drill-down. Existing `/runs` and `/traces` routes remain available for compatibility.

## Operating Harness Checks

`sb quality harness` is the offline operating-harness layer. It does not call
live providers and does not edit files. It reports the local constraints and
review pressure that help coding agents work predictably:

- `audit` checks coverage gaps, oversized agent-hostile files, missing
  remediation hints, skill validation metadata, docs hygiene, and pending replay
  coverage.
- `review --role <role>` runs a deterministic role check. Supported roles are
  `reliability`, `security-policy`, `runtime-contract`, `frontend-ux`,
  `docs-help`, and `test-strategy`.
- `gc` turns repeated failures, replay backlog, missing validation metadata, and
  weak deterministic checks into human-reviewable improvement proposals.
- `scan`, `process`, `revalidate`, `enrich`, `status`, and `export` form the
  persisted local pipeline for candidate findings. Scan stores matcher
  candidates in the work database, process materializes deduplicated findings,
  revalidate marks current verdicts, enrich adds recent git context, status
  reports counts, and export emits JSON or per-finding Markdown.

Harness reports are structured for agents and CI. Every finding includes an
`id`, `severity`, `surface`, `role`, evidence payload, remediation `fix_hint`,
and gate recommendation. Audit reports also separate coverage gaps, stale rules,
oversized agent-hostile source files, missing remediation hints, and missing
replay/eval coverage so follow-up agents can route work without reading the
whole repository.

The persisted harness pipeline is deterministic and offline-safe. It uses a
local matcher registry with noise tiers (`precise`, `normal`, `noisy`) for
runtime reliability, security-policy, prompt-boundary, integration side-effect,
filesystem-boundary, frontend, docs/help, and test-strategy pressure. Pipeline
state lives in the work database tables `quality_harness_runs` and
`quality_harness_file_records`; `BLOCK` findings are folded into the composite
quality gate.

Docs hygiene turns the agent-operability rules into checks. It verifies that
`AGENTS.md` stays a routing table, `docs/INDEX.md` matches the current docs
tree, active plans keep required lifecycle metadata, and active plans are listed
in both MkDocs nav and the component test-entrypoint table.

Review roles are intentionally narrow:

| Role | Primary pressure |
| --- | --- |
| `reliability` | timeouts, network/process calls, and brittle runtime behavior |
| `security-policy` | unsafe execution patterns and policy-sensitive code |
| `runtime-contract` | stream contracts, schema drift, and agent-hostile source files |
| `frontend-ux` | changed UI files that need ergonomic and visual review |
| `docs-help` | user-facing CLI changes without docs or schema refreshes |
| `test-strategy` | source changes that lack focused tests |

The harness GC command is advisory in v1. It reads existing quality summaries,
replay backlog, repeated regressions, missing fix hints, and skill validation
metadata, then emits proposals for humans to approve. It never edits `AGENTS.md`,
skills, docs, or replay cases on its own.

Multi-agent campaign descriptors live with background sessions. They describe a
goal, role assignments, token/time budgets, success metrics, review roles, and
merge gates. Write-capable role assignments default to task-workspace isolation
so campaign runners can coordinate multiple agents without sharing one mutable
checkout.

## Canonical Quality Model

Phase 1 keeps raw stores where they already live and adds one normalized quality layer on top:

- runtime DB: `events`, `tool_calls`, `decision_traces`
- work DB: eval runs, autotune runs, improvement artifacts, materialized quality summaries
- grounded store: persisted grounded reasoning trajectories

Each control-plane record is summarized into a canonical `QualityRunSummary` keyed by `QualityRunRef`.

### Quality dimensions

- `completion_rate`
- `failure_rate`
- `blocked_rate`
- `latency_p50_ms`
- `latency_p95_ms`
- `retrieval_quality`
- `groundedness`
- `faithfulness`
- `tool_correctness`
- `tool_restraint`
- `clarity`
- `overall_score`

## Eval Families

Every major route or lane should map into one or more of these families:

| Family | What it covers | Typical sources |
| --- | --- | --- |
| Runtime health | trace coverage, failures, blocked runs, latency, approval friction | decision traces, runtime events, tool calls |
| Deterministic regressions | golden SQL, workflow, and artifact checks | `sb eval run`, artifact evals |
| Behavioral judges | runtime prompt judges and session judges | `eval.*` events, conversation improvement judges |
| Scenario / trajectory evals | retrieval-heavy and replay-heavy scenarios | grounded evals, autotune packs, simulation guards |

Any surface without at least one deterministic or scenario check is treated as a `coverage_gap`.

## Coverage Matrix

The control plane tracks an explicit coverage matrix in code.

Current surfaces:

| Surface | Route / lane | Source of truth | Deterministic checks | Judge checks | Scenario checks | Gate inputs |
| --- | --- | --- | --- | --- | --- | --- |
| chat | `repl_prompt` | runtime decision traces + prompt judges + improvement runs | improvement synthetic guards | faithfulness / conversation judges | session replay and improvement runs | trace health + judge aggregates + improvement guards |
| retrieval | `vault_retrieval` | traces + grounded trajectories + prompt judges | retrieval-oriented eval suites | retrieval quality / faithfulness | grounded eval families | trace health + grounded suites + judges |
| cognition | `antahkarana_loop` | Antahkarana impulse/impression traces + autotune experience artifacts | full-loop cognitive fixtures | optional prompt/layer judges | cognitive-loop benchmark packs | layer outcome rates + safety blocks + trace health |
| data | SQL / workflow surfaces | eval harness summaries | golden eval suites | optional runtime judges | artifact scenarios | trace health + deterministic suite status |
| autotune | benchmark lanes | autotune runs + confirmation reports | confirmation guards | judge summaries | benchmark packs and confirmations | trace health + benchmark and confirmation outcomes |

## Gate Policy

The composite gate wraps the existing release-gate evaluator instead of replacing it.

Possible decisions:

- `ALLOW`: deterministic checks pass and no degrade or block condition is active
- `DEGRADE`: latency regressed, blocked rate regressed, or judge scores dropped
- `HITL`: not enough sample size or coverage confidence to trust an automated decision
- `BLOCK`: relevant deterministic or scenario suites failed, trace coverage is broken, or runtime failure spikes crossed severe thresholds

Relevant surface routing:

- chat / prompt changes: prompt judges + improvement guards + trace health
- retrieval changes: retrieval evals + grounded evals + trace health
- SQL / data changes: golden eval harness + trace health
- autotune changes: benchmark packs + confirmation metrics + trace health

## Signal Sources And Join Order

Signals are normalized from:

- decision traces
- runtime `eval.*` events
- eval harness runs
- grounded trajectories
- autotune runs
- improvement run reports

Join precedence is:

1. `trace_id`
2. `session_id`
3. explicit `run_id` or `batch_id`
4. standalone suite artifact when no run-level join exists

New eval or improvement flows should emit `trace_id` whenever a run-level trace exists.

## Baseline Prompt Judges

All non-grader prompt templates now receive a default runtime judge bundle unless a prompt explicitly opts out with `metadata.judge_policy: none`.

Baseline bundle:

- `response_relevance`
- `response_completeness`
- `response_clarity`
- `response_faithfulness`

`response_faithfulness` remains context-gated and only runs when grounded context is available. This keeps judge coverage broad without forcing unsupported faithfulness checks on prompts that have no context payload.

## From Session Failure To Improvement Pressure

The intended operator loop is:

1. A runtime trace, judge event, or grounded rollout shows a failure or regression.
2. The control plane materializes that as a quality run with regression flags,
   suite health impact, and a proposed replay case.
3. Improvement and autotune artifacts linked by `trace_id`, `session_id`, or
   `run_id` are folded into the same quality run.
4. Operators inspect `/quality` or `sb quality show <id>` to see the trace
   timeline, eval outcomes, approvals, replay-case proposal, and linked
   improvement/autotune artifacts.
5. The replay case is promoted into a private/internal scenario suite for the
   affected route or lane.
6. Prompt, tool, routing, MCP, browser, and memory changes are gated against the
   replay suite before promotion.
7. Recurring signatures increase benchmark pressure until the failure stops
   recurring in fresh traces.

This is deliberately trace-to-eval-to-fix, not public-benchmark chasing. Public
benchmarks can still be useful smoke signals, but private replay cases from real
failures are the control-plane source of truth.

`sb quality summary --json` now exposes a `replay_backlog` section. Each entry is
a proposed internal replay case with:

- source `quality_run_id`, `trace_id`, and `session_id`
- route or lane target
- failure signatures
- target internal replay suite
- priority derived from severity and recurrence

`sb quality show <quality-run-id> --json` includes the replay proposal for that
run when the run failed, blocked, or carried regression flags.

Promote a replay proposal when it should become release-gating pressure:

```bash
sb quality replay-cases --status proposed --json
sb quality promote-replay replay:trace:<trace-id> --notes "guard regression before prompt changes"
```

Promotion creates an `internal_replay:<route-or-lane>` eval run with a proposed
case. Proposed internal replay suites are treated as `HITL` by the composite
gate for matching surfaces until they are executed and resolved. Failed replay
suites block the gate like any other scenario failure.

## Typical Workflow

Check overall posture:

```bash
sb quality summary
sb quality gate --surface retrieval
```

Inspect recent runs:

```bash
sb quality runs --limit 25
sb quality show trace:<trace-id> --json
```

Inspect suite health:

```bash
sb quality suites --json
sb quality replay-cases --json
```

Inspect operating-harness pressure before or after agent-generated changes:

```bash
sb quality harness audit --changed-only --json
sb quality harness review --role runtime-contract --changed-only --json
sb quality harness gc --last 7d --json
```

Inspect the full-history autotune experience that mutation planners can use:

```bash
sb autotune experience list repl_prompt --json
sb autotune experience frontier repl_prompt --json
sb autotune experience show repl_prompt <run-id> --json
sb autotune experience context repl_prompt --json
sb autotune experience context antahkarana_loop --json
```

Experience manifests include raw per-case JSONL traces plus a compact
`trace_summary.json`. For Antahkarana runs, that summary captures layer outcome
counts, salience/confidence tuning signals, block layers, and failure patterns
such as over-processing, under-attention, missing layers, or missed blocks.

Run the Antahkarana lane directly when a change touches attention routing,
confidence thresholds, safety gates, memory consolidation, or the full cognitive
loop:

```bash
sb autotune bench antahkarana_loop --pack smoke --json
```

Run underlying sources directly when deeper validation is needed:

```bash
sb eval run --json
sb grounded eval --json
sb autotune report repl_prompt --last 5 --json
sb autotune report antahkarana_loop --last 5 --json
sb improve conversations reports <batch-id> --json
```

## Phase 2 Direction

Phase 2 is the active-learning layer on top of the same control plane:

- promote replay backlog entries into executable private eval suites
- seed benchmark pressure from real failures across more routes
- rank top regressions by impact and recurrence
- gate prompt, tool, and routing changes against the replay suites they touch
- use composite quality scores for lane health
- make grounded low-score families influence related prompt and retrieval lanes

## Related Docs

- [../reference/cli.md](../reference/cli.md)
- [../guides/grounded-reasoning.md](../guides/grounded-reasoning.md)
- [../explanation/architecture.md](../explanation/architecture.md)
