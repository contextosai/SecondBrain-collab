"""Tests for Wave 5D — cost-per-trusted-outcome accounting."""

from __future__ import annotations

import pytest

from brain.kernel.tokenomics import CostBreakdown, OutcomeRecord, TokenomicsLedger


def _outcome(wf, *, model_cents=100.0, trusted=True, **cost_kw) -> OutcomeRecord:
    flags = (
        dict(accepted=True, grounded=True, policy_compliant=True)
        if trusted
        else dict(accepted=True, grounded=False, policy_compliant=True)
    )
    return OutcomeRecord(
        workflow_id=wf, cost=CostBreakdown(model_cost_cents=model_cents, **cost_kw), **flags
    )


def test_trusted_requires_all_three_flags():
    base = CostBreakdown()
    assert OutcomeRecord("w", base, accepted=True, grounded=True, policy_compliant=True).trusted
    assert not OutcomeRecord(
        "w", base, accepted=True, grounded=True, policy_compliant=False
    ).trusted
    assert not OutcomeRecord(
        "w", base, accepted=False, grounded=True, policy_compliant=True
    ).trusted
    assert not OutcomeRecord(
        "w", base, accepted=True, grounded=False, policy_compliant=True
    ).trusted


def test_cost_per_trusted_outcome_reflects_trust_rate():
    led = TokenomicsLedger()
    # 4 runs at 100c each; only 2 trusted -> 400/2 = 200c per trusted outcome
    led.record(_outcome("w", trusted=True))
    led.record(_outcome("w", trusted=True))
    led.record(_outcome("w", trusted=False))
    led.record(_outcome("w", trusted=False))
    rep = led.report()
    assert rep.outcomes == 4
    assert rep.trusted_outcomes == 2
    assert rep.total_cost_cents == pytest.approx(400.0)
    assert rep.cost_per_trusted_outcome_cents == pytest.approx(200.0)
    assert rep.trusted_rate == pytest.approx(0.5)


def test_zero_trusted_outcomes_is_none_not_zero():
    led = TokenomicsLedger()
    led.record(_outcome("w", trusted=False))
    rep = led.report()
    assert rep.cost_per_trusted_outcome_cents is None
    assert rep.tokens_per_trusted_outcome is None


def test_cost_breakdown_sums_all_line_items():
    cb = CostBreakdown(
        model_cost_cents=10,
        tool_exec_cost_cents=2,
        retrieval_cost_cents=1,
        eval_cost_cents=3,
        human_review_cost_cents=5,
    )
    assert cb.total_cost_cents == pytest.approx(21.0)


def test_total_tokens_sums_all_classes():
    cb = CostBreakdown(
        uncached_input_tokens=10,
        cached_input_tokens=20,
        output_tokens=5,
        reasoning_tokens=4,
        tool_result_tokens=3,
        retrieval_tokens=2,
        eval_tokens=6,
        retry_tokens=1,
    )
    assert cb.total_tokens == 51


def test_retry_and_eval_ratios():
    led = TokenomicsLedger()
    led.record(
        OutcomeRecord(
            "w",
            CostBreakdown(output_tokens=80, retry_tokens=10, eval_tokens=10),
            accepted=True,
            grounded=True,
            policy_compliant=True,
        )
    )
    rep = led.report()
    assert rep.retry_token_ratio == pytest.approx(0.10)
    assert rep.eval_overhead_ratio == pytest.approx(0.10)


def test_cache_hit_rate():
    led = TokenomicsLedger()
    led.record(
        OutcomeRecord(
            "w",
            CostBreakdown(cached_input_tokens=75, uncached_input_tokens=25),
            accepted=True,
            grounded=True,
            policy_compliant=True,
        )
    )
    assert led.report().cache_hit_rate == pytest.approx(0.75)


def test_per_workflow_filtering():
    led = TokenomicsLedger()
    led.record(_outcome("refund", model_cents=100, trusted=True))
    led.record(_outcome("refund", model_cents=100, trusted=False))
    led.record(_outcome("research", model_cents=50, trusted=True))
    refund = led.report(workflow_id="refund")
    research = led.report(workflow_id="research")
    assert refund.outcomes == 2 and refund.trusted_outcomes == 1
    assert refund.cost_per_trusted_outcome_cents == pytest.approx(200.0)
    assert research.cost_per_trusted_outcome_cents == pytest.approx(50.0)
    assert set(led.workflow_ids()) == {"refund", "research"}


def test_empty_ledger_is_safe():
    rep = TokenomicsLedger().report()
    assert rep.outcomes == 0
    assert rep.cost_per_trusted_outcome_cents is None
    assert rep.cache_hit_rate == 0.0
    assert rep.trusted_rate == 0.0
