from __future__ import annotations

from pathlib import Path

import pytest

from brain.autotune.evaluators.memory import MemoryRetrievalEvaluator
from brain.autotune.registry import LaneRegistry


def test_memory_retrieval_lane_is_registered() -> None:
    registry = LaneRegistry()
    spec = registry.get("memory_retrieval")

    assert spec.evaluator == "memory.retrieval"
    assert registry.evaluator_exists("memory.retrieval")
    assert "brain/evals/memory/**" in spec.frozen_paths
    assert spec.session_defaults is not None
    assert spec.session_defaults.pack == "core"
    assert spec.confirmation_policy is not None
    assert spec.confirmation_policy.expanded_pack_name == "regression"
    guard_names = {guard.name for guard in spec.guards}
    assert {"p95_latency_ms", "memory_turn_cost_usd", "throughput_cases_per_sec"} <= guard_names


def test_memory_retrieval_evaluator_smoke() -> None:
    spec = LaneRegistry().get("memory_retrieval")
    result = MemoryRetrievalEvaluator().evaluate(
        spec=spec,
        workspace_root=Path.cwd(),
        run_id="memory-smoke",
        pack="smoke",
    )

    assert result.primary_metric_name == "f1_at_10"
    assert result.primary_metric_value > 0.0
    assert result.metadata["cases"] == 2
    assert "p95_latency_ms" in result.guard_metrics
    assert "compression_ratio" in result.guard_metrics


def test_memory_retrieval_evaluator_core_uses_public_shape_packs() -> None:
    spec = LaneRegistry().get("memory_retrieval")
    result = MemoryRetrievalEvaluator().evaluate(
        spec=spec,
        workspace_root=Path.cwd(),
        run_id="memory-core",
        pack="core",
    )

    assert result.primary_metric_name == "f1_at_10"
    assert result.primary_metric_value > 0.0
    assert result.metadata["cases"] > 2
    assert result.metadata["benchmark_style_counts"] == {
        "beam": 3,
        "locomo": 3,
        "longmemeval": 3,
    }
    assert result.guard_metrics["p95_latency_ms"] > 0.0
    assert result.guard_metrics["throughput_cases_per_sec"] > 0.0
    assert result.guard_metrics["memory_turn_cost_usd"] > 0.0
    assert result.guard_metrics["cost_savings_usd"] >= 0.0
    assert any(detail.metadata.get("benchmark_style") == "beam" for detail in result.case_details)


def test_memory_retrieval_evaluator_regression_pack_is_larger() -> None:
    spec = LaneRegistry().get("memory_retrieval")
    result = MemoryRetrievalEvaluator().evaluate(
        spec=spec,
        workspace_root=Path.cwd(),
        run_id="memory-regression",
        pack="regression",
    )

    assert result.metadata["cases"] > 9
    assert result.metadata["benchmark_style_counts"]["beam"] >= 6
    assert result.guard_metrics["p95_latency_ms"] > 0.0
    assert result.guard_metrics["throughput_tokens_per_sec"] > 0.0


def test_memory_retrieval_evaluator_requires_named_pack_fixture(tmp_path) -> None:
    spec = LaneRegistry().get("memory_retrieval")

    with pytest.raises(FileNotFoundError):
        MemoryRetrievalEvaluator().evaluate(
            spec=spec,
            workspace_root=tmp_path,
            run_id="missing-core",
            pack="core",
        )
