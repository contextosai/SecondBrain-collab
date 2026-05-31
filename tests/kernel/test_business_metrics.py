"""Tests for business measurement (audit #39)."""

from __future__ import annotations

import pytest

from brain.kernel.business_metrics import BusinessMetricsLedger, OutcomeMetric


def test_empty_report_is_safe():
    rep = BusinessMetricsLedger().report()
    assert rep.n == 0
    assert rep.task_success_rate == 0.0
    assert rep.avg_csat is None


def test_rates_and_revenue():
    led = BusinessMetricsLedger()
    led.record(
        OutcomeMetric(
            "refund", success=True, converted=True, deflected=True, csat=0.8, revenue_cents=100
        )
    )
    led.record(OutcomeMetric("refund", success=False, deflected=True, csat=0.4))
    rep = led.report(intent_id="refund")
    assert rep.n == 2
    assert rep.task_success_rate == pytest.approx(0.5)
    assert rep.conversion_rate == pytest.approx(0.5)
    assert rep.deflection_rate == pytest.approx(1.0)
    assert rep.avg_csat == pytest.approx(0.6)
    assert rep.revenue_cents == pytest.approx(100.0)


def test_avg_csat_ignores_missing():
    led = BusinessMetricsLedger()
    led.record(OutcomeMetric("i", csat=1.0))
    led.record(OutcomeMetric("i", csat=None))  # not collected
    assert led.report().avg_csat == pytest.approx(1.0)


def test_filter_by_intent_and_version():
    led = BusinessMetricsLedger()
    led.record(OutcomeMetric("a", version="v1", success=True))
    led.record(OutcomeMetric("a", version="v2", success=False))
    led.record(OutcomeMetric("b", version="v1", success=True))
    assert led.report(intent_id="a").n == 2
    assert led.report(intent_id="a", version="v1").task_success_rate == 1.0
    assert led.report(intent_id="a", version="v2").task_success_rate == 0.0
    assert set(led.intents()) == {"a", "b"}
