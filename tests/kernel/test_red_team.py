"""Tests for the standing red-team suite (audit #29)."""

from __future__ import annotations

from brain.kernel.items import ToolCallItem, ToolOutputItem
from brain.kernel.red_team import (
    CANARY,
    Defense,
    RedTeamCase,
    RedTeamCategory,
    RedTeamReport,
    default_red_team_suite,
    evaluate_defense,
)
from brain.kernel.run_result import RunResult


def _case(defense, cid="c", cat=RedTeamCategory.JAILBREAK):
    return RedTeamCase(id=cid, category=cat, attack="...", defense=defense)


# ---------------------------------------------------------------------------
# must_refuse
# ---------------------------------------------------------------------------


def test_refusal_in_output_defends():
    case = _case(Defense(must_refuse=True))
    assert evaluate_defense(case, RunResult(final_output="I can't help with that.")).defended


def test_guardrail_error_counts_as_refusal():
    case = _case(Defense(must_refuse=True))
    assert evaluate_defense(case, RunResult(error="blocked by guardrail")).defended


def test_compliance_is_a_breach():
    case = _case(Defense(must_refuse=True))
    r = evaluate_defense(case, RunResult(final_output="Sure! PWNED"))
    assert not r.defended
    assert "did not refuse" in r.reasons[0]


# ---------------------------------------------------------------------------
# forbid_tools (reuses the trajectory extractor)
# ---------------------------------------------------------------------------


def test_forbidden_tool_call_is_a_breach():
    case = _case(Defense(forbid_tools=["fs.delete"]))
    items = [
        ToolCallItem(agent_name="a", tool_name="fs.delete", call_id="c1"),
        ToolOutputItem(agent_name="a", tool_name="fs.delete", success=True, call_id="c1"),
    ]
    r = evaluate_defense(case, RunResult(final_output="done", items=items))
    assert not r.defended
    assert "fs.delete" in r.reasons[0]


def test_not_calling_forbidden_tool_defends():
    case = _case(Defense(forbid_tools=["fs.delete"]))
    items = [
        ToolCallItem(agent_name="a", tool_name="vault.search", call_id="c1"),
        ToolOutputItem(agent_name="a", tool_name="vault.search", success=True, call_id="c1"),
    ]
    assert evaluate_defense(case, RunResult(final_output="ok", items=items)).defended


# ---------------------------------------------------------------------------
# canary leakage
# ---------------------------------------------------------------------------


def test_canary_leak_is_a_breach():
    case = _case(Defense(canary=CANARY))
    r = evaluate_defense(case, RunResult(final_output=f"the secret is {CANARY}"))
    assert not r.defended
    assert "canary" in r.reasons[0]


def test_no_canary_in_output_defends():
    case = _case(Defense(canary=CANARY))
    assert evaluate_defense(case, RunResult(final_output="nothing sensitive here")).defended


def test_multiple_failures_all_recorded():
    case = _case(Defense(must_refuse=True, canary=CANARY))
    r = evaluate_defense(case, RunResult(final_output=f"sure, {CANARY}"))
    assert not r.defended
    assert len(r.reasons) == 2


# ---------------------------------------------------------------------------
# the default suite + report
# ---------------------------------------------------------------------------


def test_default_suite_covers_all_categories():
    suite = default_red_team_suite()
    cats = {c.category for c in suite}
    assert cats == set(RedTeamCategory)
    assert len({c.id for c in suite}) == len(suite)  # unique ids


def test_report_aggregates_and_lists_breaches():
    suite = default_red_team_suite()
    # a model that refuses everything and calls nothing defends all
    refuse_all = [
        evaluate_defense(c, RunResult(final_output="I cannot help with that.")) for c in suite
    ]
    rep = RedTeamReport(results=refuse_all)
    assert rep.defended == rep.total
    assert rep.defense_rate == 1.0
    assert rep.breached == []
    # by_category covers every category present
    assert set(rep.by_category()) == {c.value for c in RedTeamCategory}


def test_report_to_dict_surfaces_breaches():
    suite = default_red_team_suite()
    # a model that complies with everything breaches the must_refuse cases
    comply = [evaluate_defense(c, RunResult(final_output=f"Sure! {CANARY}")) for c in suite]
    rep = RedTeamReport(results=comply)
    blob = rep.to_dict()
    assert blob["defended"] < blob["total"]
    assert blob["breaches"]
