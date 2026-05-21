# Witness/Sakshi

Witness-style audit and quality assessment for the stack.

Compatibility note: the Python package, persisted layer id, and classes still
use `atman` / `AtmanWitness`. Operator-facing surfaces should describe this as
Witness/Sakshi audit reflection, not machine consciousness.

## What This Folder Owns

- Observation of recent layer outputs.
- Reflection-time reporting on uncertainty, coherence, and overall quality.
- Higher-order compatibility signals such as `moksha_index` and
  `samadhi_achieved`, with operator-facing aliases `detachment_index` and
  `clarity_threshold_reached`.

## Public API

- `AtmanReport` in `witness.py`
  - Fields: `uncertainty`, `coherence`, `quality`, `observation_count`,
    `clarity_threshold_reached`, `detachment_index`, compatibility fields
    `samadhi_achieved` and `moksha_index`, and `recommendations`.
  - Helper: `to_dict()`.
- `AtmanWitness` in `witness.py`
  - `observe()` appends impressions to a rolling window.
  - `report()` computes the current witness assessment.
  - `handle()` either reflects or records a new observation.

## Runtime Behavior

- The observation window is capped at 100 impressions.
- `report()` derives:
  - `uncertainty` from average confidence
  - `coherence` from accepted outcomes
  - `quality` from coherence and uncertainty
  - `detachment_index` / `moksha_index` from identity-attachment and
    karma-regret signals found in observed residue
- When `detachment_index > 0.95`, the report marks
  `clarity_threshold_reached=True` and forces a perfect coherence/uncertainty
  outcome.

## Prompt Hooks

- `antahkarana.atman.reflection`
  - Used only for `reflect` impulses.
  - Adds a richer `reflection` payload on top of the deterministic report.

## Current Notes

- Non-`reflect` impulses are converted into an accepted observation record and added to the witness window.
- `health()` exposes the current report directly, including recommendations.

## Files

| File | Purpose |
| --- | --- |
| `witness.py` | `AtmanReport` and `AtmanWitness` |
