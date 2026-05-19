"""Tests for the Usage tracker and cost estimator."""

from __future__ import annotations

from brain.kernel.usage import CostRates, RequestUsage, Usage, estimate_cost_cents


def test_empty_usage_defaults():
    u = Usage()
    assert u.input_tokens == 0
    assert u.output_tokens == 0
    assert u.total_tokens == 0
    assert u.requests == 0
    assert u.per_request == []


def test_from_call_records_one_request():
    u = Usage.from_call(input_tokens=100, output_tokens=50)
    assert u.requests == 1
    assert u.input_tokens == 100
    assert u.output_tokens == 50
    assert u.total_tokens == 150
    assert len(u.per_request) == 1
    assert u.per_request[0].input_tokens == 100


def test_from_call_clamps_negative_and_extreme_cached():
    u = Usage.from_call(input_tokens=-50, output_tokens=10, cached_input_tokens=999)
    assert u.input_tokens == 0
    assert u.cached_input_tokens == 0  # clamped to input_tokens=0


def test_uncached_input_tokens():
    u = Usage.from_call(input_tokens=100, output_tokens=20, cached_input_tokens=30)
    assert u.uncached_input_tokens == 70


def test_add_accumulates_and_extends_per_request():
    base = Usage.from_call(input_tokens=100, output_tokens=50)
    base.add(Usage.from_call(input_tokens=200, output_tokens=30))
    assert base.requests == 2
    assert base.input_tokens == 300
    assert base.output_tokens == 80
    assert len(base.per_request) == 2


def test_add_preserves_per_request_when_present():
    base = Usage()
    other = Usage.from_call(input_tokens=10, output_tokens=5)
    base.add(other)
    assert base.requests == 1
    assert len(base.per_request) == 1


def test_add_clamps_cached_to_input():
    base = Usage(input_tokens=50, cached_input_tokens=40)
    other = Usage(input_tokens=10, cached_input_tokens=30)
    base.add(other)
    # After accumulation cached_input_tokens (70) > input_tokens (60), should clamp.
    assert base.cached_input_tokens == base.input_tokens == 60


def test_operator_add_does_not_mutate_operands():
    a = Usage.from_call(input_tokens=10, output_tokens=5)
    b = Usage.from_call(input_tokens=20, output_tokens=10)
    c = a + b
    assert c.input_tokens == 30
    assert a.input_tokens == 10  # untouched
    assert b.input_tokens == 20


def test_to_from_dict_round_trip():
    u = Usage.from_call(
        input_tokens=100, output_tokens=50, cached_input_tokens=30, reasoning_tokens=10
    )
    u.add(Usage.from_call(input_tokens=10, output_tokens=2))
    restored = Usage.from_dict(u.to_dict())
    assert restored.input_tokens == u.input_tokens
    assert restored.cached_input_tokens == u.cached_input_tokens
    assert restored.reasoning_tokens == u.reasoning_tokens
    assert len(restored.per_request) == len(u.per_request)


# ---------------------------------------------------------------------------
# Cost estimation
# ---------------------------------------------------------------------------


def test_estimate_cost_basic():
    u = Usage(input_tokens=1000, output_tokens=500)
    rates = CostRates(in_cents_per_1k=0.30, out_cents_per_1k=1.50)
    cost = estimate_cost_cents(u, rates)
    assert cost == 1000 * 0.30 / 1000 + 500 * 1.50 / 1000  # 0.30 + 0.75


def test_estimate_cost_with_cached_input_discount():
    u = Usage(input_tokens=1000, output_tokens=500, cached_input_tokens=900)
    rates = CostRates(in_cents_per_1k=1.0, out_cents_per_1k=2.0, cached_in_cents_per_1k=0.1)
    cost = estimate_cost_cents(u, rates)
    # 100 uncached @ 1.0/1k + 900 cached @ 0.1/1k + 500 out @ 2.0/1k
    assert cost == (100 * 1.0 + 900 * 0.1 + 500 * 2.0) / 1000


def test_estimate_cost_cached_defaults_to_full_rate():
    u = Usage(input_tokens=1000, cached_input_tokens=500)
    rates = CostRates(in_cents_per_1k=1.0, out_cents_per_1k=2.0)
    cost = estimate_cost_cents(u, rates)
    # No cached rate set → cached billed at full rate.
    assert cost == 1000 * 1.0 / 1000


def test_estimate_cost_reasoning_tokens():
    u = Usage(reasoning_tokens=1000, output_tokens=0)
    rates = CostRates(in_cents_per_1k=0, out_cents_per_1k=2.0, reasoning_cents_per_1k=3.0)
    cost = estimate_cost_cents(u, rates)
    assert cost == 1000 * 3.0 / 1000


def test_request_usage_total():
    r = RequestUsage(input_tokens=10, output_tokens=20)
    assert r.total_tokens == 30
    d = r.to_dict()
    assert d["total_tokens"] == 30
