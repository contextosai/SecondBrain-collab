"""Tests for the AutoTune ↔ SEPL bridge."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from brain.autogenesis.bridges.autotune_bridge import (
    ANTAHKARANA_RESOURCE_NAME,
    AutoTuneObjective,
    AutoTuneOptimizer,
    ensure_antahkarana_resource,
)
from brain.autogenesis.rspl.entity import EntityType
from brain.autogenesis.rspl.registry import ResourceRegistry
from brain.autogenesis.sepl.loop import EvolutionaryLoop
from brain.autogenesis.sepl.spaces import Hypothesis, Objective, Trace
from brain.autogenesis.sepl.variables import VariableLifting


class _StubEngine:
    def __init__(self, report):
        self._report = report
        self.calls = 0

    def calibrate(self, *args, **kwargs):
        self.calls += 1
        return self._report


def _cfg(weights=None):
    return SimpleNamespace(
        salience_weights=weights or {"recency": 0.5, "relevance": 0.5},
        confidence_threshold=0.30,
        salience_threshold=0.25,
    )


@pytest.fixture
def registry(tmp_path: Path) -> ResourceRegistry:
    return ResourceRegistry(tmp_path / "agp.db")


def test_ensure_antahkarana_resource_is_idempotent(registry: ResourceRegistry) -> None:
    ensure_antahkarana_resource(registry, _cfg())
    ensure_antahkarana_resource(registry, _cfg())
    lineage = registry.lineage(EntityType.MEM, ANTAHKARANA_RESOURCE_NAME)
    assert len(lineage) == 1  # second call must not write a new record


def test_autotune_optimizer_returns_modification(registry: ResourceRegistry) -> None:
    ensure_antahkarana_resource(registry, _cfg())
    report = SimpleNamespace(
        suggested_weights={"recency": 0.8, "relevance": 0.2},
        suggested_confidence_threshold=0.4,
        suggested_salience_threshold=0.3,
        quality_score=0.9,
        calibration_samples=100,
    )
    optimizer = AutoTuneOptimizer(_StubEngine(report), db_path="ignored")
    lifted = VariableLifting(registry).lift(types=[EntityType.MEM])
    mod = optimizer(lifted, Trace(run_id="t"), Hypothesis())
    assert len(mod.edits) == 1
    edit = mod.edits[0]
    assert edit.payload["salience_weights"]["recency"] == 0.8
    assert edit.payload["confidence_threshold"] == 0.4


def test_autotune_optimizer_skips_when_resource_missing(
    registry: ResourceRegistry,
) -> None:
    # No antahkarana resource registered
    report = SimpleNamespace(
        suggested_weights={},
        suggested_confidence_threshold=0.3,
        suggested_salience_threshold=0.25,
        quality_score=0.5,
        calibration_samples=0,
    )
    optimizer = AutoTuneOptimizer(_StubEngine(report), db_path="ignored")
    lifted = VariableLifting(registry).lift(types=[EntityType.MEM])
    mod = optimizer(lifted, Trace(run_id="t"), Hypothesis())
    assert mod.edits == []


def test_autotune_optimizer_gracefully_handles_engine_errors(
    registry: ResourceRegistry,
) -> None:
    ensure_antahkarana_resource(registry, _cfg())

    class _Broken:
        def calibrate(self, *a, **kw):
            raise RuntimeError("boom")

    optimizer = AutoTuneOptimizer(_Broken(), db_path="ignored")
    lifted = VariableLifting(registry).lift(types=[EntityType.MEM])
    mod = optimizer(lifted, Trace(run_id="t"), Hypothesis())
    assert mod.edits == []
    assert "failed" in mod.summary


def test_autotune_evaluator_uses_quality_score(registry: ResourceRegistry) -> None:
    ensure_antahkarana_resource(registry, _cfg())
    report = SimpleNamespace(
        suggested_weights={"recency": 0.8},
        suggested_confidence_threshold=0.4,
        suggested_salience_threshold=0.3,
        quality_score=0.85,
        calibration_samples=50,
    )
    optimizer = AutoTuneOptimizer(_StubEngine(report), db_path="ignored")
    objective = AutoTuneObjective(optimizer, accept_threshold=0.6)

    # First call: no report yet → baseline
    baseline = objective(VariableLifting(registry).lift(), Objective(task="t"))
    assert baseline.score == 0.0 and not baseline.passed

    # Run the optimizer to populate last_report
    optimizer(
        VariableLifting(registry).lift(types=[EntityType.MEM]), Trace(run_id="r"), Hypothesis()
    )
    post = objective(VariableLifting(registry).lift(), Objective(task="t"))
    assert post.score == 0.85
    assert post.passed is True


def test_autotune_loop_commits_new_version(registry: ResourceRegistry) -> None:
    ensure_antahkarana_resource(registry, _cfg())
    report = SimpleNamespace(
        suggested_weights={"recency": 0.9},
        suggested_confidence_threshold=0.45,
        suggested_salience_threshold=0.33,
        quality_score=0.9,
        calibration_samples=200,
    )
    engine = _StubEngine(report)
    optimizer = AutoTuneOptimizer(engine, db_path="ignored")
    evaluator = AutoTuneObjective(optimizer, accept_threshold=0.5)
    loop = EvolutionaryLoop(registry, improve=optimizer, evaluate=evaluator)

    result = loop.run(
        objective=Objective(task="autotune"),
        trace=Trace(run_id="r"),
        scope_names=[(EntityType.MEM, ANTAHKARANA_RESOURCE_NAME)],
    )
    assert result.status == "ok"
    assert result.committed
    latest = registry.version_manager.latest(EntityType.MEM, ANTAHKARANA_RESOURCE_NAME)
    assert latest.exported_schemas["salience_weights"] == {"recency": 0.9}
    assert latest.exported_schemas["confidence_threshold"] == 0.45
