# Grounded Reasoning Subsystem

KARL-inspired closed-corpus QA, eval, and synthesis for SecondBrain.

## Smoke test

```bash
# Deterministic answer (no LLM)
sb grounded answer "What is SecondBrain?"

# Run eval suite
sb grounded eval --json

# Run tests
.venv/bin/python -m pytest tests/infra/test_grounded.py -v
```

## Module structure

- `harness/` — environment, agent, strategy, lifecycle, trajectory
- `tools/` — retrieval-only vector search tool
- `retrieval/` — typed contracts, index manifest
- `plugins/` — compression, budgets, citations
- `evals/` — multi-family eval suite + judges
- `store/` — trajectory persistence (SQLite)
- `observability/` — metrics + reporting
- `synthesis/` — QA generation, dedup, solver rollouts, quality filter
- `rewards/` — nugget, citation, efficiency reward components
- `serving/` — parallel thinking + aggregation
- `training/` — replay dataset building + export
