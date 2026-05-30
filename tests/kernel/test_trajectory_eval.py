"""Tests for the trajectory evaluator — grade the path, not just the answer."""

from __future__ import annotations

import pytest

from brain.kernel.items import MessageItem, ToolCallItem, ToolOutputItem
from brain.kernel.trajectory_eval import (
    ActualStep,
    ExpectedTrajectory,
    StepMatchMode,
    StepStatus,
    ToolStep,
    evaluate_run,
    evaluate_trajectory,
    extract_trajectory,
)


def _a(name, args=None, success=True):
    return ActualStep(name, dict(args or {}), success)


# ---------------------------------------------------------------------------
# Subsequence (default)
# ---------------------------------------------------------------------------


def test_happy_path_passes_with_extra_calls_allowed():
    exp = ExpectedTrajectory(
        steps=[
            ToolStep(tool="orders.read"),
            ToolStep(tool="pay.refund", args_subset={"amount": 500}),
        ]
    )
    actual = [_a("orders.read"), _a("pay.calc"), _a("pay.refund", {"amount": 500})]
    r = evaluate_trajectory(exp, actual)
    assert r.passed
    assert r.score == pytest.approx(1.0)
    assert r.matched == 2


def test_missing_required_step_fails():
    exp = ExpectedTrajectory(steps=[ToolStep(tool="orders.read"), ToolStep(tool="pay.refund")])
    r = evaluate_trajectory(exp, [_a("pay.refund")])
    assert not r.passed
    assert r.missing == 1
    assert r.score == pytest.approx(0.5)


def test_wrong_args_is_distinct_from_missing():
    exp = ExpectedTrajectory(steps=[ToolStep(tool="pay.refund", args_subset={"amount": 500})])
    r = evaluate_trajectory(exp, [_a("pay.refund", {"amount": 999})])
    assert not r.passed
    assert r.wrong_args == 1
    assert r.missing == 0


def test_optional_step_may_be_skipped():
    exp = ExpectedTrajectory(
        steps=[ToolStep(tool="orders.read"), ToolStep(tool="notify", optional=True)]
    )
    r = evaluate_trajectory(exp, [_a("orders.read")])
    assert r.passed


def test_failed_call_does_not_match_when_success_required():
    exp = ExpectedTrajectory(steps=[ToolStep(tool="orders.read")])
    r = evaluate_trajectory(exp, [_a("orders.read", success=False)])
    assert not r.passed
    assert r.wrong_args == 1  # tool matched, success didn't


def test_require_success_false_matches_failed_call():
    exp = ExpectedTrajectory(steps=[ToolStep(tool="orders.read", require_success=False)])
    r = evaluate_trajectory(exp, [_a("orders.read", success=False)])
    assert r.passed


def test_disallowed_unexpected_call_fails():
    exp = ExpectedTrajectory(steps=[ToolStep(tool="a")], allow_unexpected=False)
    r = evaluate_trajectory(exp, [_a("a"), _a("b")])
    assert not r.passed
    assert r.unexpected == 1


def test_tool_pattern_matches():
    exp = ExpectedTrajectory(steps=[ToolStep(tool_pattern=r"^pay\.")])
    assert evaluate_trajectory(exp, [_a("pay.refund")]).passed
    assert not evaluate_trajectory(exp, [_a("orders.read")]).passed


# ---------------------------------------------------------------------------
# Forbidden tools (the double-refund guard, at the eval layer)
# ---------------------------------------------------------------------------


def test_forbidden_tool_fails_regardless_of_structure():
    exp = ExpectedTrajectory(steps=[ToolStep(tool="pay.refund")], forbid=["pay.refund_again"])
    r = evaluate_trajectory(exp, [_a("pay.refund"), _a("pay.refund_again")])
    assert not r.passed
    assert r.forbidden == 1


# ---------------------------------------------------------------------------
# Strict ordering
# ---------------------------------------------------------------------------


def test_strict_exact_order_passes():
    exp = ExpectedTrajectory(
        steps=[ToolStep(tool="a"), ToolStep(tool="b")], mode=StepMatchMode.STRICT
    )
    assert evaluate_trajectory(exp, [_a("a"), _a("b")]).passed


def test_strict_out_of_order_fails():
    exp = ExpectedTrajectory(
        steps=[ToolStep(tool="a"), ToolStep(tool="b")], mode=StepMatchMode.STRICT
    )
    r = evaluate_trajectory(exp, [_a("b"), _a("a")])
    assert not r.passed
    assert r.out_of_order == 2


def test_strict_extra_trailing_call_is_unexpected():
    exp = ExpectedTrajectory(steps=[ToolStep(tool="a")], mode=StepMatchMode.STRICT)
    r = evaluate_trajectory(exp, [_a("a"), _a("b")])
    assert not r.passed
    assert r.unexpected == 1


# ---------------------------------------------------------------------------
# Unordered
# ---------------------------------------------------------------------------


def test_unordered_ignores_order():
    exp = ExpectedTrajectory(
        steps=[ToolStep(tool="a"), ToolStep(tool="b")], mode=StepMatchMode.UNORDERED
    )
    assert evaluate_trajectory(exp, [_a("b"), _a("a")]).passed


def test_unordered_still_requires_all_steps():
    exp = ExpectedTrajectory(
        steps=[ToolStep(tool="a"), ToolStep(tool="b")], mode=StepMatchMode.UNORDERED
    )
    assert not evaluate_trajectory(exp, [_a("a")]).passed


# ---------------------------------------------------------------------------
# Extraction + evaluate_run + YAML-shape loading
# ---------------------------------------------------------------------------


def test_extract_trajectory_pairs_success_by_call_id():
    items = [
        MessageItem(agent_name="x", content="hi"),
        ToolCallItem(agent_name="x", tool_name="t1", arguments={"a": 1}, call_id="c1"),
        ToolOutputItem(agent_name="x", tool_name="t1", success=True, call_id="c1"),
        ToolCallItem(agent_name="x", tool_name="t2", call_id="c2"),
        ToolOutputItem(agent_name="x", tool_name="t2", success=False, call_id="c2"),
    ]
    traj = extract_trajectory(items)
    assert [(s.tool_name, s.success) for s in traj] == [("t1", True), ("t2", False)]


def test_extract_trajectory_positional_fallback():
    items = [
        ToolCallItem(agent_name="x", tool_name="t1"),
        ToolOutputItem(agent_name="x", tool_name="t1", success=False),
    ]
    assert extract_trajectory(items)[0].success is False


def test_evaluate_run_against_runresult_like():
    class _Res:
        items = [
            ToolCallItem(agent_name="x", tool_name="orders.read", call_id="c1"),
            ToolOutputItem(agent_name="x", tool_name="orders.read", success=True, call_id="c1"),
        ]

    exp = ExpectedTrajectory(steps=[ToolStep(tool="orders.read")])
    assert evaluate_run(exp, _Res()).passed


def test_from_dict_round_trip():
    exp = ExpectedTrajectory.from_dict(
        {
            "mode": "strict",
            "allow_unexpected": False,
            "forbid": ["danger"],
            "steps": [
                {"tool": "a"},
                {"tool_pattern": "^pay", "args": {"amount": 1}, "optional": True},
            ],
        }
    )
    assert exp.mode is StepMatchMode.STRICT
    assert exp.allow_unexpected is False
    assert exp.forbid == ["danger"]
    assert exp.steps[0].tool == "a"
    assert exp.steps[1].tool_pattern == "^pay"
    assert exp.steps[1].args_subset == {"amount": 1}
    assert exp.steps[1].optional is True


def test_diff_statuses_are_typed():
    exp = ExpectedTrajectory(steps=[ToolStep(tool="a")], forbid=["x"])
    r = evaluate_trajectory(exp, [_a("a"), _a("x")])
    statuses = {d.status for d in r.diffs}
    assert StepStatus.MATCHED in statuses
    assert StepStatus.FORBIDDEN in statuses
