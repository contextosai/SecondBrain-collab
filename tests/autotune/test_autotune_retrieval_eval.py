from __future__ import annotations

from pathlib import Path

from brain.autotune.evaluators.retrieval import RetrievalEvaluator
from brain.autotune.registry import LaneRegistry


def test_retrieval_evaluator_smoke() -> None:
    spec = LaneRegistry().get("vault_retrieval")
    result = RetrievalEvaluator().evaluate(
        spec=spec,
        workspace_root=Path.cwd(),
        run_id="smoke",
    )
    assert result.primary_metric_name == "ndcg_at_5"
    assert 0.0 <= result.primary_metric_value <= 1.0
    assert "p95_latency_ms" in result.guard_metrics
    assert len(result.case_details) >= 10
