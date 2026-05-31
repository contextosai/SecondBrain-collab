"""Tests for the kernel eval harness."""

from __future__ import annotations

import asyncio
import sys
import textwrap
import types

import pytest

from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.eval import (
    EvalCase,
    EvalLoadError,
    EvalMatcher,
    EvalRunner,
    EvalSuite,
    load_suite_from_yaml,
)
from brain.kernel.run_result import RunResult


# ---------------------------------------------------------------------------
# Matchers — happy paths
# ---------------------------------------------------------------------------


def test_exact_passes_on_string_match():
    m = EvalMatcher(kind="exact", config={"text": "hello"})
    ok, msg = m.check(RunResult(final_output="hello"))
    assert ok is True
    assert msg == ""


def test_exact_fails_on_mismatch():
    m = EvalMatcher(kind="exact", config={"text": "hello"})
    ok, msg = m.check(RunResult(final_output="hello!"))
    assert ok is False
    assert "expected exact" in msg


def test_contains_string_passes():
    m = EvalMatcher(kind="contains", config={"text": "world"})
    assert m.check(RunResult(final_output="hello world"))[0] is True


def test_contains_list_all_required():
    m = EvalMatcher(kind="contains", config={"text": ["alpha", "beta"]})
    ok, _ = m.check(RunResult(final_output="alpha and beta walk into a bar"))
    assert ok is True


def test_contains_list_missing_one_fails():
    m = EvalMatcher(kind="contains", config={"text": ["alpha", "gamma"]})
    ok, msg = m.check(RunResult(final_output="alpha and beta"))
    assert ok is False
    assert "gamma" in msg


def test_contains_case_insensitive():
    m = EvalMatcher(kind="contains", config={"text": "WORLD", "case_sensitive": False})
    assert m.check(RunResult(final_output="hello world"))[0] is True


def test_regex_passes_when_pattern_matches():
    m = EvalMatcher(kind="regex", config={"pattern": r"\d+"})
    assert m.check(RunResult(final_output="answer is 42"))[0] is True


def test_regex_fails_when_pattern_misses():
    m = EvalMatcher(kind="regex", config={"pattern": r"\d+"})
    ok, msg = m.check(RunResult(final_output="no numbers"))
    assert ok is False
    assert "did not match" in msg


def test_json_path_present_passes():
    m = EvalMatcher(kind="json_path", config={"path": "$.summary", "present": True})
    ok, _ = m.check(RunResult(final_output='{"summary": "hi"}'))
    assert ok is True


def test_json_path_equals_matches():
    m = EvalMatcher(kind="json_path", config={"path": "$.hits[0]", "equals": "doc-1"})
    assert m.check(RunResult(final_output='{"hits": ["doc-1"]}'))[0] is True


def test_json_path_missing_key_fails():
    m = EvalMatcher(kind="json_path", config={"path": "$.ghost", "present": True})
    ok, msg = m.check(RunResult(final_output='{"summary": "x"}'))
    assert ok is False
    assert "did not resolve" in msg


def test_json_path_non_json_output_fails():
    m = EvalMatcher(kind="json_path", config={"path": "$.x", "present": True})
    ok, msg = m.check(RunResult(final_output="not json"))
    assert ok is False
    assert "not valid JSON" in msg


def test_error_contains_passes_when_error_present():
    m = EvalMatcher(kind="error_contains", config={"text": "guardrail"})
    assert m.check(RunResult(error="output_guardrail_tripped:deny"))[0] is True


def test_error_contains_fails_when_no_error():
    m = EvalMatcher(kind="error_contains", config={"text": "guardrail"})
    ok, msg = m.check(RunResult(final_output="ok"))
    assert ok is False
    assert "did not error" in msg


# ---------------------------------------------------------------------------
# Matchers — config errors
# ---------------------------------------------------------------------------


def test_unknown_matcher_kind_fails():
    m = EvalMatcher(kind="bogus")
    ok, msg = m.check(RunResult(final_output="x"))
    assert ok is False
    assert "bogus" in msg


def test_exact_missing_text_fails():
    ok, msg = EvalMatcher(kind="exact").check(RunResult(final_output="x"))
    assert ok is False
    assert "missing `text`" in msg


def test_custom_matcher_invokes_python_callable(monkeypatch):
    module = types.ModuleType("fake_eval_module")

    def my_checker(config, result):
        return result.final_output == "expected"

    module.my_checker = my_checker
    monkeypatch.setitem(sys.modules, "fake_eval_module", module)

    m = EvalMatcher(kind="custom", config={"callable": "fake_eval_module:my_checker"})
    assert m.check(RunResult(final_output="expected"))[0] is True
    assert m.check(RunResult(final_output="nope"))[0] is False


def test_custom_matcher_missing_callable_fails():
    m = EvalMatcher(kind="custom", config={})
    ok, msg = m.check(RunResult(final_output="x"))
    assert ok is False
    assert "module:function" in msg


def test_custom_matcher_non_bool_return_fails(monkeypatch):
    module = types.ModuleType("fake_eval_nonbool")
    module.my_checker = lambda config, result: "yes"
    monkeypatch.setitem(sys.modules, "fake_eval_nonbool", module)
    m = EvalMatcher(kind="custom", config={"callable": "fake_eval_nonbool:my_checker"})
    ok, msg = m.check(RunResult(final_output="x"))
    assert ok is False
    assert "must return bool" in msg


# ---------------------------------------------------------------------------
# Suite loading
# ---------------------------------------------------------------------------


def test_load_minimal_suite_from_string():
    text = textwrap.dedent(
        """
        cases:
          - id: case_1
            input: hello
            matchers:
              - kind: contains
                text: world
        """
    )
    suite = load_suite_from_yaml(text)
    assert len(suite.cases) == 1
    assert suite.cases[0].id == "case_1"
    assert suite.cases[0].input == "hello"
    assert suite.cases[0].matchers[0].kind == "contains"


def test_load_suite_with_agent_and_provider():
    text = textwrap.dedent(
        """
        agent: research.yaml
        provider: anthropic
        cases:
          - input: hi
        """
    )
    suite = load_suite_from_yaml(text)
    assert suite.agent_path == "research.yaml"
    assert suite.provider == "anthropic"


def test_load_suite_empty_cases_rejected():
    with pytest.raises(EvalLoadError, match="non-empty `cases:`"):
        load_suite_from_yaml("cases: []\n")


def test_load_suite_missing_input_rejected():
    text = "cases:\n  - id: x\n"
    with pytest.raises(EvalLoadError, match="missing `input`"):
        load_suite_from_yaml(text)


def test_load_suite_duplicate_case_id_rejected():
    text = textwrap.dedent(
        """
        cases:
          - id: dup
            input: a
          - id: dup
            input: b
        """
    )
    with pytest.raises(EvalLoadError, match="duplicate case id"):
        load_suite_from_yaml(text)


def test_load_suite_unknown_matcher_kind_rejected():
    text = textwrap.dedent(
        """
        cases:
          - id: x
            input: y
            matchers:
              - kind: bogus
        """
    )
    with pytest.raises(EvalLoadError, match="must be one of"):
        load_suite_from_yaml(text)


def test_load_suite_default_case_ids_assigned():
    text = "cases:\n  - input: a\n  - input: b\n"
    suite = load_suite_from_yaml(text)
    assert [c.id for c in suite.cases] == ["case_0", "case_1"]


def test_load_suite_from_path(tmp_path):
    f = tmp_path / "s.yaml"
    f.write_text("cases:\n  - input: hi\n    matchers:\n      - kind: contains\n        text: hi\n")
    suite = load_suite_from_yaml(f)
    assert suite.source_path == f
    assert len(suite.cases) == 1


# ---------------------------------------------------------------------------
# EvalRunner
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_runner_passes_when_all_matchers_pass():
    suite = EvalSuite(
        cases=[
            EvalCase(
                id="c1",
                input="hi",
                matchers=[EvalMatcher(kind="contains", config={"text": "world"})],
            )
        ]
    )

    async def case_runner(agent, case):
        return RunResult(final_output="hello world")

    runner = EvalRunner(AgentDefinition(name="t"), case_runner)
    report = await runner.run(suite)
    assert report.ok is True
    assert report.passed == 1
    assert report.failed == 0
    assert report.pass_rate == 1.0


@pytest.mark.asyncio
async def test_runner_records_matcher_failures():
    suite = EvalSuite(
        cases=[
            EvalCase(
                id="c1",
                input="hi",
                matchers=[
                    EvalMatcher(kind="contains", config={"text": "missing"}),
                ],
            )
        ]
    )

    async def case_runner(agent, case):
        return RunResult(final_output="hello world")

    report = await EvalRunner(AgentDefinition(name="t"), case_runner).run(suite)
    assert report.failed == 1
    assert "[contains]" in report.cases[0].matcher_failures[0]


@pytest.mark.asyncio
async def test_runner_handles_case_runner_exception():
    suite = EvalSuite(cases=[EvalCase(id="c1", input="hi")])

    async def boom(agent, case):
        raise RuntimeError("provider died")

    report = await EvalRunner(AgentDefinition(name="t"), boom).run(suite)
    assert report.failed == 1
    assert "provider died" in report.cases[0].matcher_failures[0]
    assert report.cases[0].error == "provider died"


@pytest.mark.asyncio
async def test_runner_timeout_per_case():
    suite = EvalSuite(cases=[EvalCase(id="slow", input="hi", timeout_s=0.05)])

    async def slow(agent, case):
        await asyncio.sleep(1.0)
        return RunResult(final_output="ok")

    report = await EvalRunner(AgentDefinition(name="t"), slow).run(suite)
    assert report.failed == 1
    assert "timed out" in report.cases[0].matcher_failures[0]


@pytest.mark.asyncio
async def test_runner_fail_fast_stops_after_first_failure():
    suite = EvalSuite(
        cases=[
            EvalCase(
                id="c1",
                input="x",
                matchers=[EvalMatcher(kind="contains", config={"text": "WONT"})],
            ),
            EvalCase(id="c2", input="y"),
        ]
    )

    seen: list[str] = []

    async def runner(agent, case):
        seen.append(case.id)
        return RunResult(final_output="hi")

    report = await EvalRunner(AgentDefinition(name="t"), runner, fail_fast=True).run(suite)
    assert seen == ["c1"]
    assert report.total == 1


@pytest.mark.asyncio
async def test_runner_continues_past_failure_by_default():
    suite = EvalSuite(
        cases=[
            EvalCase(
                id="c1",
                input="x",
                matchers=[EvalMatcher(kind="contains", config={"text": "WONT"})],
            ),
            EvalCase(id="c2", input="y"),
        ]
    )

    async def runner(agent, case):
        return RunResult(final_output="hi")

    report = await EvalRunner(AgentDefinition(name="t"), runner).run(suite)
    assert report.total == 2
    assert report.failed == 1
    assert report.passed == 1


@pytest.mark.asyncio
async def test_runner_reports_when_case_runner_returns_wrong_type():
    suite = EvalSuite(cases=[EvalCase(id="c1", input="x")])

    async def bad(agent, case):
        return "not a RunResult"

    report = await EvalRunner(AgentDefinition(name="t"), bad).run(suite)
    assert report.failed == 1
    assert "expected RunResult" in report.cases[0].matcher_failures[0]


@pytest.mark.asyncio
async def test_runner_handles_sync_case_runner():
    suite = EvalSuite(cases=[EvalCase(id="c1", input="x")])

    def sync_runner(agent, case):
        return RunResult(final_output="ok")

    report = await EvalRunner(AgentDefinition(name="t"), sync_runner).run(suite)
    assert report.ok is True


# ---------------------------------------------------------------------------
# EvalReport
# ---------------------------------------------------------------------------


def test_report_to_dict_round_trips():
    suite = EvalSuite(cases=[EvalCase(id="c1", input="x")])

    async def runner(agent, case):
        return RunResult(final_output="hi")

    report = asyncio.run(EvalRunner(AgentDefinition(name="t"), runner).run(suite))
    payload = report.to_dict()
    assert payload["total"] == 1
    assert payload["passed"] == 1
    assert payload["pass_rate"] == 1.0
    assert payload["cases"][0]["case_id"] == "c1"


# ---------------------------------------------------------------------------
# Trajectory evals wired into the suite (Wave 5E follow-on)
# ---------------------------------------------------------------------------


def _tool_items(*calls):
    """Build paired ToolCallItem/ToolOutputItem from (tool, args, success) tuples."""
    from brain.kernel.items import ToolCallItem, ToolOutputItem

    items = []
    for i, spec in enumerate(calls):
        tool, args, success = (spec + ({}, True))[:3] if len(spec) < 3 else spec
        cid = f"c{i}"
        items.append(
            ToolCallItem(agent_name="a", tool_name=tool, arguments=dict(args), call_id=cid)
        )
        items.append(ToolOutputItem(agent_name="a", tool_name=tool, success=success, call_id=cid))
    return items


def test_load_suite_parses_trajectory_block():
    text = textwrap.dedent(
        """
        cases:
          - id: refund
            input: refund it
            trajectory:
              mode: subsequence
              forbid: [pay.refund_again]
              steps:
                - tool: orders.read
                - tool: pay.refund
                  args: {amount: 500}
        """
    )
    suite = load_suite_from_yaml(text)
    traj = suite.cases[0].trajectory
    assert traj is not None
    assert traj.mode.value == "subsequence"
    assert traj.forbid == ["pay.refund_again"]
    assert traj.steps[1].args_subset == {"amount": 500}


def test_load_suite_rejects_non_mapping_trajectory():
    text = "cases:\n  - id: c\n    input: x\n    trajectory: [1, 2]\n"
    with pytest.raises(EvalLoadError):
        load_suite_from_yaml(text)


def _trajectory_suite():
    from brain.kernel.trajectory_eval import ExpectedTrajectory, ToolStep

    return EvalSuite(
        cases=[
            EvalCase(
                id="refund",
                input="refund it",
                trajectory=ExpectedTrajectory(
                    steps=[ToolStep(tool="orders.read"), ToolStep(tool="pay.refund")],
                    forbid=["pay.refund_again"],
                ),
            )
        ]
    )


@pytest.mark.asyncio
async def test_trajectory_pass_sets_score_and_passes():
    suite = _trajectory_suite()

    async def case_runner(agent, case):
        return RunResult(final_output="done", items=_tool_items(("orders.read",), ("pay.refund",)))

    report = await EvalRunner(AgentDefinition(name="t"), case_runner).run(suite)
    assert report.cases[0].passed is True
    assert report.cases[0].trajectory_score == 1.0


@pytest.mark.asyncio
async def test_trajectory_failure_fails_case_with_message():
    suite = _trajectory_suite()

    async def case_runner(agent, case):
        # skips orders.read AND calls the forbidden double-refund
        return RunResult(
            final_output="done",
            items=_tool_items(("pay.refund",), ("pay.refund_again",)),
        )

    report = await EvalRunner(AgentDefinition(name="t"), case_runner).run(suite)
    c = report.cases[0]
    assert c.passed is False
    assert c.trajectory_score is not None and c.trajectory_score < 1.0
    assert any(f.startswith("[trajectory]") for f in c.matcher_failures)
    assert "trajectory_score" in c.to_dict()


@pytest.mark.asyncio
async def test_matcher_and_trajectory_both_enforced():
    """A case passes only when matchers AND trajectory pass."""
    from brain.kernel.trajectory_eval import ExpectedTrajectory, ToolStep

    suite = EvalSuite(
        cases=[
            EvalCase(
                id="both",
                input="x",
                matchers=[EvalMatcher(kind="contains", config={"text": "done"})],
                trajectory=ExpectedTrajectory(steps=[ToolStep(tool="orders.read")]),
            )
        ]
    )

    async def good(agent, case):
        return RunResult(final_output="done", items=_tool_items(("orders.read",)))

    async def matcher_fails(agent, case):
        return RunResult(final_output="nope", items=_tool_items(("orders.read",)))

    assert (await EvalRunner(AgentDefinition(name="t"), good).run(suite)).cases[0].passed is True
    bad = (await EvalRunner(AgentDefinition(name="t"), matcher_fails).run(suite)).cases[0]
    assert bad.passed is False
    assert bad.trajectory_score == 1.0  # trajectory was fine; the matcher failed


@pytest.mark.asyncio
async def test_no_trajectory_block_leaves_score_none():
    suite = EvalSuite(cases=[EvalCase(id="c", input="x")])

    async def case_runner(agent, case):
        return RunResult(final_output="anything")

    report = await EvalRunner(AgentDefinition(name="t"), case_runner).run(suite)
    assert report.cases[0].passed is True
    assert report.cases[0].trajectory_score is None
