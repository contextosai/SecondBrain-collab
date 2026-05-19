# Chitta

Persistent multi-store memory and consolidation.

## What This Folder Owns

- Storage and recall for episodic, semantic, procedural, preference, and value memories.
- Memory decay, reconsolidation, importance weighting, and replay helpers.
- Prompt-backed extraction of one or more memories from a single residue.
- Higher-order synthesis of sattvic memories into reusable value statements.

## Public API

- `ChittaStore` in `store.py`
  - Core layer handler.
  - Methods: `store()`, `recall()`, `get()`, `update()`, `stats()`, `synthesize_sutras()`.
- Models and helpers
  - `ChittaMemory` in `models.py`
  - `ForgettingCurve` in `decay.py`
  - `ImportanceWeighter` in `importance.py`
  - `Reconsolidator` in `reconsolidation.py`
  - `EmotionalTagger` in `emotional_tagger.py`
  - `TensionTracker` in `tension_tracker.py`
  - `MemorySummarizer` in `summarizer.py`
  - `ExperienceReplayBuffer` and `ReplayResult` in `replay_buffer.py`

## Runtime Behavior

- Valid store types are `episodic`, `semantic`, `procedural`, `preference`, and `value`.
- `handle()` supports:
  - `consolidate`: stores new memories from the impulse residue
  - `recall`: retrieves matching memories and optionally reconsolidates them
- Consolidation behavior:
  - infers a store type when one is not provided
  - preserves `trace_id`, `effects`, `identity_context`, and `plan` in metadata
  - carries forward the impulse `guna` into memory metadata when present
- Recall behavior:
  - filters by live strength
  - respects `top_k`
  - updates accessed memories when reconsolidation is enabled

## Prompt Hooks

- `antahkarana.chitta.consolidation`
  - Can extract multiple memories from a single residue.
- `antahkarana.chitta.svadhyaya`
  - Used by `synthesize_sutras()` to turn recent sattvic memories into high-importance `value` memories.

## Storage

- `chitta_memories`
- `chitta_tensions`

## Eval Harness

`ChittaEvalHarness` in `evals.py` measures four metric families — all deterministic, no LLM.

| Metric | What it measures | Key output |
| --- | --- | --- |
| **Recall precision** | Fraction of recalled memories that are truly relevant | `RecallMetrics.precision`, `.recall`, `.f1` |
| **Stale-memory rate** | Fraction of memories decayed below usable strength | `StaleMetrics.stale_rate`, `.strength_histogram` |
| **Contradiction rate** | Unresolved tensions relative to memory population | `ContradictionMetrics.contradiction_rate` |
| **Context helpfulness** | Keyword coverage of retrieved context vs. expected answer | `HelpfulnessMetrics.avg_helpfulness` |

### Usage

```python
from brain.antahkarana.chitta.evals import ChittaEvalHarness, RecallGolden, QAPair

harness = ChittaEvalHarness(chitta_store)

# Define ground-truth cases
goldens = [RecallGolden(query="Python", relevant_ids=["m1", "m2"])]
qa_pairs = [QAPair(query="Python", expected_keywords=["dynamic", "typing"])]

# Run all four families
result = harness.run_all(recall_goldens=goldens, qa_pairs=qa_pairs)
print(result.summary())
```

### CLI

```bash
sb antahkarana chitta-eval          # human-readable report
sb antahkarana chitta-eval --json   # machine-readable
```

### Smoke test

```bash
.venv/bin/python -m pytest tests/autotune/test_chitta_evals.py -q
```

## Files

| File | Purpose |
| --- | --- |
| `store.py` | `ChittaStore` and layer handlers |
| `models.py` | `ChittaMemory` dataclass |
| `decay.py` | Live strength decay calculations |
| `importance.py` | Importance heuristics |
| `reconsolidation.py` | Memory refresh on reuse |
| `emotional_tagger.py` | Valence and arousal tagging |
| `tension_tracker.py` | Conflict tracking between memories |
| `summarizer.py` | Multi-memory summarization |
| `replay_buffer.py` | Replay and pruning utilities |
| `evals.py` | Eval harness — recall, staleness, contradiction, helpfulness |
