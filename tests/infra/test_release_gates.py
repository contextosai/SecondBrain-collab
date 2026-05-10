"""Release gate evaluator tests."""

from __future__ import annotations

from brain.eval import ReleaseGateEvaluator


def _row(status: str, latency_ms: int) -> dict:
    return {"status": status, "latency_ms": latency_ms}


def test_release_gate_hitl_when_no_samples() -> None:
    decision = ReleaseGateEvaluator(min_samples=3).evaluate([])
    assert decision.gate == "HITL"
    assert decision.recursive_budget_block_count == 0
    assert decision.recursive_budget_block_rate == 0.0


def test_release_gate_blocks_on_high_failure_rate() -> None:
    rows = [
        _row("failed", 100),
        _row("failed", 120),
        _row("completed", 80),
        _row("completed", 90),
        _row("completed", 110),
    ]
    decision = ReleaseGateEvaluator(min_samples=5, block_failure_rate=0.30).evaluate(rows)
    assert decision.gate == "BLOCK"


def test_release_gate_degrades_on_latency_or_moderate_failures() -> None:
    rows = [
        _row("completed", 100),
        _row("completed", 120),
        _row("failed", 130),
        _row("completed", 6000),
        _row("completed", 6100),
    ]
    decision = ReleaseGateEvaluator(
        min_samples=5, block_failure_rate=0.50, degrade_failure_rate=0.10
    ).evaluate(rows)
    assert decision.gate == "DEGRADE"


def test_release_gate_allows_when_thresholds_satisfied() -> None:
    rows = [
        _row("completed", 100),
        _row("completed", 120),
        _row("completed", 130),
        _row("completed", 110),
        _row("completed", 90),
    ]
    decision = ReleaseGateEvaluator(min_samples=5).evaluate(rows)
    assert decision.gate == "ALLOW"


def test_release_gate_degrades_on_recursive_budget_block_rate() -> None:
    rows = [
        {**_row("blocked", 100), "has_recursive_budget_block": True},
        _row("completed", 120),
        _row("completed", 130),
        _row("completed", 110),
        _row("completed", 90),
    ]
    decision = ReleaseGateEvaluator(
        min_samples=5,
        block_failure_rate=0.50,
        degrade_failure_rate=0.50,
        degrade_blocked_rate=0.50,
        degrade_recursive_budget_block_rate=0.10,
    ).evaluate(rows)

    assert decision.gate == "DEGRADE"
    assert decision.recursive_budget_block_count == 1
    assert decision.recursive_budget_block_rate == 0.2
    assert any("Recursive budget block rate 20.0% (1/5)" in reason for reason in decision.reasons)
