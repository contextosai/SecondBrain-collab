"""Tests for the wave planner."""

from __future__ import annotations

import pytest

from brain.kernel.wave_planner import (
    PlannedCall,
    PlannerHints,
    WavePlanError,
    plan_waves,
)


def test_empty_input_yields_empty_plan():
    plan = plan_waves([])
    assert plan.waves == []
    assert plan.total_calls == 0
    assert plan.num_waves == 0


def test_independent_calls_share_one_wave():
    plan = plan_waves(
        [
            PlannedCall(call_id="a", tool_name="search"),
            PlannedCall(call_id="b", tool_name="search"),
            PlannedCall(call_id="c", tool_name="fetch"),
        ]
    )
    assert plan.waves == [["a", "b", "c"]]
    assert plan.num_waves == 1


def test_dependent_chain_serialises_into_waves():
    plan = plan_waves(
        [
            PlannedCall(call_id="a", tool_name="search"),
            PlannedCall(call_id="b", tool_name="summarise", depends_on=["a"]),
            PlannedCall(call_id="c", tool_name="extract", depends_on=["b"]),
        ]
    )
    assert plan.waves == [["a"], ["b"], ["c"]]


def test_mixed_parallel_and_serial():
    plan = plan_waves(
        [
            PlannedCall(call_id="a", tool_name="search"),
            PlannedCall(call_id="b", tool_name="search"),
            PlannedCall(call_id="c", tool_name="merge", depends_on=["a", "b"]),
        ]
    )
    assert plan.waves == [["a", "b"], ["c"]]


def test_preserves_input_order_within_wave():
    plan = plan_waves(
        [
            PlannedCall(call_id="z", tool_name="t"),
            PlannedCall(call_id="a", tool_name="t"),
            PlannedCall(call_id="m", tool_name="t"),
        ]
    )
    # Same wave; should be in input order.
    assert plan.waves == [["z", "a", "m"]]


def test_dangling_dep_raises():
    with pytest.raises(WavePlanError, match="unknown 'missing'"):
        plan_waves([PlannedCall(call_id="a", tool_name="t", depends_on=["missing"])])


def test_duplicate_call_id_raises():
    with pytest.raises(WavePlanError, match="duplicate call_id"):
        plan_waves(
            [
                PlannedCall(call_id="a", tool_name="t"),
                PlannedCall(call_id="a", tool_name="t"),
            ]
        )


def test_cycle_raises():
    with pytest.raises(WavePlanError, match="cycle"):
        plan_waves(
            [
                PlannedCall(call_id="a", tool_name="t", depends_on=["b"]),
                PlannedCall(call_id="b", tool_name="t", depends_on=["a"]),
            ]
        )


def test_wave_for_lookup():
    plan = plan_waves(
        [
            PlannedCall(call_id="a", tool_name="x"),
            PlannedCall(call_id="b", tool_name="y", depends_on=["a"]),
        ]
    )
    assert plan.wave_for("a") == 0
    assert plan.wave_for("b") == 1
    assert plan.wave_for("missing") is None


def test_hints_infer_dependency():
    hints = PlannerHints(produces=[("summarise", "doc_id", "search")])
    plan = plan_waves(
        [
            PlannedCall(call_id="s", tool_name="search", arguments={"q": "x"}),
            PlannedCall(call_id="m", tool_name="summarise", arguments={"doc_id": "abc"}),
        ],
        hints=hints,
    )
    # m consumes doc_id, search produces docs → m depends on s, separate waves.
    assert plan.waves == [["s"], ["m"]]


def test_hints_do_not_create_self_dep_or_back_reference():
    """Hints only insert deps for *earlier* calls — no cycles, no self-deps."""
    hints = PlannerHints(produces=[("search", "q", "search")])
    plan = plan_waves(
        [
            PlannedCall(call_id="s1", tool_name="search", arguments={"q": "x"}),
            PlannedCall(call_id="s2", tool_name="search", arguments={"q": "y"}),
        ],
        hints=hints,
    )
    # s2 consumes q; earlier search s1 produces search → s2 depends on s1.
    # s1 does not depend on itself.
    assert plan.waves == [["s1"], ["s2"]]


def test_total_calls_counts_across_waves():
    plan = plan_waves(
        [
            PlannedCall(call_id="a", tool_name="t"),
            PlannedCall(call_id="b", tool_name="t", depends_on=["a"]),
            PlannedCall(call_id="c", tool_name="t", depends_on=["b"]),
        ]
    )
    assert plan.total_calls == 3
    assert plan.num_waves == 3
