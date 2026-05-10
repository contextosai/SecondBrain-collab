# Viveka

Guardrails, ethics checks, and policy-aware approval.

## What This Folder Owns

- The approval gate between reasoning and action.
- Core safety checks such as destructiveness, consent, confidence, and evidence.
- Optional value, precedent, stakeholder, and policy checks.
- Prompt-backed consequence reasoning where deterministic rules need reinforcement.

## Public API

- `VivekaGate` in `gate.py`
  - Main layer handler.
  - Methods: `evaluate()`, `handle()`, `health()`.
- Check helpers in `checks.py`
  - `ValueAlignmentCheck`
  - `PrecedentCheck`
  - `ConsequenceModeler`
  - `StakeholderImpactCheck`
  - `YamaNiyamaCheck`
- Models in `models.py`
  - `VivekaCheck`
  - `VivekaVerdict`

## Runtime Behavior

- Core checks always run:
  - `policy`
  - `consent`
  - `truthfulness`
  - `source_reliability`
- Optional checks depend on config and wiring:
  - `value_alignment`
  - `precedent`
  - `consequence`
  - `stakeholder_impact`
  - `yama_niyama`
  - `decision_policy`
  - `llm_consequence`
- `handle()` returns:
  - `accepted` with `checks_passed` when everything clears
  - `rejected` with `concerns` otherwise

## Prompt Hooks

- `antahkarana.viveka.consequence`
  - Additional consequence check layered on top of deterministic approval.
- `antahkarana.viveka.karmic_resonance`
  - Used inside `PrecedentCheck` to detect semantic similarity to prior regrets.
- `antahkarana.viveka.yama_check`
  - Used by `YamaNiyamaCheck` for broader ethical restraint evaluation.

## Integration Notes

- `ValueAlignmentCheck` and `StakeholderImpactCheck` depend on an `ahamkara_layer`.
- `PrecedentCheck` depends on a `karma_ledger`.
- `decision_policy` only runs when a policy catalog is wired in and enabled in config.

## Files

| File | Purpose |
| --- | --- |
| `gate.py` | `VivekaGate` orchestration |
| `checks.py` | Individual ethics and policy checks |
| `models.py` | Shared verdict models |
