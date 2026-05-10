# Buddhi

Reasoning, contradiction handling, and action selection.

## What This Folder Owns

- Confidence calibration over working memory assembled by `manas`.
- Contradiction and change detection across context windows.
- Strategy selection for `direct_answer`, `search_more`, or `synthesize`.
- Cost-benefit ranking and decision memo generation.

## Public API

- `BuddhiEngine` in `engine.py`
  - Main layer handler.
  - Factory: `BuddhiEngine.from_config(...)`.
- Supporting components
  - `ConfidenceCalibrator` in `confidence.py`
  - `ContradictionDetector` in `contradiction.py`
  - `ChangeDetector` and `ChangeReport` in `change_detector.py`
  - `CostBenefitAnalyzer`, `ActionOption`, `CostBenefitResult` in `cost_benefit.py`
  - `DecisionMemoGenerator` and `DecisionMemo` in `decision_memo.py`
- Models in `models.py`
  - `ConfidenceAssessment`
  - `Contradiction`
  - `BuddhiPlan`

## Runtime Behavior

- Input comes from `context_items`, `working_memory.context_items`, or `context`.
- Deterministic strategy selection is:
  - `search_more` when confidence is below `config.confidence_threshold`
  - `synthesize` when contradictions exist
  - `direct_answer` otherwise
- The returned residue includes:
  - `plan`
  - `assessment`
  - `confidence`
  - `decision`
  - `best_next_action`
  - `answer`
  - `change_report`
  - `cost_benefit`
  - `decision_memo`
  - `sources`

## Prompt Hooks

- `antahkarana.buddhi.reasoning`
  - Can change the chosen strategy if it returns a valid strategy name.
  - Confidence adjustment is bounded to `+/- 0.15`.
- `antahkarana.buddhi.decision_memo`
  - Replaces the template memo when available.

## Integration Notes

- Karma lessons and regrets are pulled into reasoning when a `karma_ledger` is wired in.
- The plan always carries through `identity_context` so later layers can stay identity-aware.

## Files

| File | Purpose |
| --- | --- |
| `engine.py` | `BuddhiEngine` orchestration |
| `confidence.py` | Confidence calibration heuristics |
| `contradiction.py` | Conflict detection across retrieved context |
| `change_detector.py` | Context diffing between cycles |
| `cost_benefit.py` | Ranked action-option scoring |
| `decision_memo.py` | Structured memo generation |
| `models.py` | Shared dataclasses for Buddhi outputs |
