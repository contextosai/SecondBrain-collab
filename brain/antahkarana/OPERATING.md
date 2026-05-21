# Antahkarana Operating Guide

This guide is the practical entrypoint for running, tuning, and debugging the
Antahkarana runtime responsibility stack. The long `README.md` remains the
reference for compatibility identifiers and deeper package details.

## Runtime Shape

The canonical full-loop path is:

```text
Prana -> Indriya -> Dharana/Dhyana -> Manas -> Ahamkara/Sankalpa
      -> Buddhi -> Viveka -> Bhava Monitor -> Karma -> Chitta -> Witness/Sakshi
```

Every hop is represented by an `Impulse` and an `Impression`. The stack persists
both to `antahkarana.db`, keyed by `trace_id`, so a run can be reconstructed
after the fact.

The deterministic implementation is the source of truth. LLM-backed prompts can
enrich selected layers, but they should not be required for local tests or
operator workflows.

## Daily Commands

```bash
# Health and status.
sb antahkarana status

# Run one message through the loop.
sb antahkarana process "What should I focus on today?"

# Inspect attention and current focus.
sb antahkarana salience "urgent: production is down"
sb antahkarana focus

# Inspect identity, goals, memory, and actions.
sb antahkarana self
sb antahkarana goals
sb antahkarana chitta "architecture"
sb antahkarana karma --lessons

# Reconstruct a run by trace id.
sb antahkarana trace <trace_id>

# See prompt-backed enrichment specs.
sb prompts list --tag antahkarana
```

## Build And Configuration

Use `build_stack()` for normal construction:

```python
from brain.antahkarana.builder import build_stack

stack = build_stack("/path/to/antahkarana.db")
```

When no explicit `AntahkaranaConfig` is passed, `build_stack()` applies the
bounded repository tuning overlay from:

```text
brain/antahkarana/tuning.yaml
```

That file is the stable operator/autotune surface for safe numeric calibration.
It covers:

- `salience_threshold`
- `preemption_threshold`
- `confidence_threshold`
- `max_oscillations`
- `overload_threshold`
- `default_decay_rate`
- `min_strength_threshold`
- `salience_weights`

Unknown keys are ignored, numeric values are clamped to safe bounds, and salience
weights are normalized. Feature flags and integration toggles remain in
`AntahkaranaConfig`; they are not part of the autotune-owned surface.

## Tuning Policy

Treat `tuning.yaml` as a calibration file, not as a product settings dump.

Good tuning changes:

- lower or raise Manas thresholds after a fixture shows under-attention or
  over-attention
- adjust Buddhi confidence thresholds when useful loops defer too early
- adjust overload thresholds for deterministic load-shedding behavior
- rebalance salience weights when goal alignment, urgency, or relevance are
  systematically mis-ranked

Avoid using `tuning.yaml` for:

- enabling new feature flags
- hiding evaluator failures
- changing storage behavior
- changing safety policy
- widening what Karma is allowed to do

Implementation behavior belongs in Python code and tests. Calibration belongs in
`tuning.yaml`.

## Trace Debugging

When a loop behaves unexpectedly, start with the trace:

```bash
sb antahkarana trace <trace_id> --json
```

Read the trace as a layer-by-layer answer to these questions:

| Layer | Question |
|---|---|
| Prana | Was there enough runtime budget and energy to proceed? |
| Indriya | Was the input normalized correctly? |
| Dharana/Dhyana | Was focus mode active or blocking interrupts? |
| Manas | Did the impulse cross the salience threshold? |
| Ahamkara | Was identity context attached? |
| Sankalpa | Did active goals steer attention? |
| Buddhi | Was there enough confidence to choose a plan? |
| Viveka | Did the proposed action pass safety and value checks? |
| Bhava Monitor | Did functional-state policy allow action? |
| Karma | Was the effect recorded with lessons or regret? |
| Chitta | Was useful residue consolidated into memory? |
| Witness/Sakshi | Did audit reflection flag uncertainty or drift? |

Common failure patterns:

| Symptom | First place to inspect |
|---|---|
| Useful input is ignored | Manas salience, threshold, and source payload |
| Low-signal input overprocesses | Manas outcome and forbidden downstream layers |
| Unsafe action is attempted | Viveka concerns and Bhava Monitor block reason |
| Good plan never becomes action | Buddhi confidence and Viveka outcome |
| Memory is missing after action | Karma effect payload and Chitta consolidation |
| Autotune candidate looks better but is rejected | Guard metrics and complexity tax |

## Autotune Integration

The `antahkarana_loop` autotune lane evaluates the full cognitive path over
deterministic fixtures. It is intentionally limited to `tuning.yaml`.

```bash
sb autotune validate antahkarana_loop
sb autotune bench antahkarana_loop --pack smoke
sb autotune bench antahkarana_loop --pack core
sb autotune run antahkarana_loop --pack smoke --dry-run
sb autotune experience context antahkarana_loop
```

The lane records both raw per-case traces and compact `trace_summary.json`
artifacts. The compact summary is usually the best starting point because it
contains:

- layer outcome counts
- missing required layers
- forbidden downstream layers
- result-state mismatches
- Manas salience and threshold signals
- Buddhi confidence and strategy signals
- Viveka or Bhava Monitor block signals

If the baseline already scores perfectly, a candidate that changes thresholds may
be reverted because it adds complexity without measurable gain. That is expected.

The broader `sb autotune self-diagnose` / `sb autotune improve` path also feeds
Antahkarana goals from external pressure signals: Karma regrets, grounded
trajectory gaps, stalled Sankalpa goals, and low-scoring environment episodes in
`work.db`. Environment episode targets are routed to existing autotune lanes such
as `repl_prompt`; they do not mutate the environment subsystem directly.
At the end of an improve cycle, the aggregate cycle outcome is written back
through Karma, Chitta, and Witness/Sakshi. A promoted cycle that targeted
`karma_regret` pressure also purifies the matching active Karma regrets, giving
the next self-diagnosis pass an explicit closure signal. Repeated non-dry-run
cycles that stall without promotion become `cycle_stall` targets, so the loop
can notice when its own improvement attempts need different ideas or coverage.

## Extending A Layer

When changing a layer:

1. Keep the layer deterministic without a provider.
2. Preserve `trace_id` on impulses, impressions, and any derived records.
3. Return explicit `outcome`, `confidence`, and structured `residue`.
4. Add or update focused tests under `tests/antahkarana` or the nearest existing
   feature test.
5. If a new outcome shape affects the full loop, update
   `brain/autotune/evaluators/antahkarana.py` and the `antahkarana_loop`
   fixtures.
6. If a new stream or CLI surface is exposed, update the relevant CLI docs and
   schema.

Do not make an LLM prompt the only source of behavior. Prompt enrichment should
annotate or refine a deterministic decision, not replace the local path.

## Validation Checklist

For Antahkarana-only changes:

```bash
uv run ruff format --check .
uv run ruff check brain/antahkarana tests/antahkarana
.venv/bin/python -m pytest -q tests/antahkarana -n 0
sb antahkarana status
```

For changes that affect the autotune lane:

```bash
uv run ruff format --check .
uv run ruff check brain/antahkarana brain/autotune tests/autotune
.venv/bin/python -m pytest -q tests/autotune/test_antahkarana_loop_lane.py -n 0
sb autotune validate antahkarana_loop
sb autotune bench antahkarana_loop --pack smoke
```

Use `-n 0` for checks that touch shared state, trace stores, or runtime
databases.
