"""Cost-rates catalog integration with the Usage tracker."""

from __future__ import annotations

import pytest

from brain.kernel.provider_info import ModelInfo, ProviderInfo
from brain.kernel.provider_registry import ProviderRegistry, reset_default_registry
from brain.kernel.usage import (
    CostRates,
    Usage,
    cost_rates_from_catalog,
    cost_rates_from_model_info,
    estimate_cost_cents,
)


# ---------------------------------------------------------------------------
# cost_rates_from_model_info — pure unit
# ---------------------------------------------------------------------------


def test_cost_rates_from_model_info_converts_usd_per_million_to_cents_per_k():
    model = ModelInfo(
        id="claude-opus-4-7",
        family="opus",
        cost_per_1m_input_tokens=5.0,
        cost_per_1m_cached_input_tokens=0.5,
        cost_per_1m_output_tokens=25.0,
    )
    rates = cost_rates_from_model_info(model)
    assert rates is not None
    # $5 / 1,000,000 == $0.005 / 1,000 == 0.5 cents / 1,000 tokens
    assert rates.in_cents_per_1k == pytest.approx(0.5)
    assert rates.out_cents_per_1k == pytest.approx(2.5)
    assert rates.cached_in_cents_per_1k == pytest.approx(0.05)


def test_cost_rates_from_model_info_returns_none_for_missing_input_cost():
    model = ModelInfo(
        id="ghost",
        family="x",
        cost_per_1m_input_tokens=None,
        cost_per_1m_output_tokens=1.0,
    )
    assert cost_rates_from_model_info(model) is None


def test_cost_rates_from_model_info_returns_none_for_missing_output_cost():
    model = ModelInfo(
        id="ghost",
        family="x",
        cost_per_1m_input_tokens=1.0,
        cost_per_1m_output_tokens=None,
    )
    assert cost_rates_from_model_info(model) is None


def test_cost_rates_from_model_info_handles_no_cached_rate():
    # cached cost None — rates produced with None for cached_in_cents_per_1k
    # so estimate_cost_cents falls back to full input rate.
    model = ModelInfo(
        id="x",
        family="x",
        cost_per_1m_input_tokens=2.0,
        cost_per_1m_output_tokens=10.0,
    )
    rates = cost_rates_from_model_info(model)
    assert rates is not None
    assert rates.cached_in_cents_per_1k is None


# ---------------------------------------------------------------------------
# cost_rates_from_catalog — through the default registry
# ---------------------------------------------------------------------------


def test_cost_rates_from_catalog_anthropic_opus_via_alias():
    """Default registry resolves alias `opus` to claude-opus-4-7."""
    reset_default_registry()
    try:
        rates = cost_rates_from_catalog("anthropic", "opus")
        assert rates is not None
        assert rates.in_cents_per_1k == pytest.approx(0.5)
        assert rates.out_cents_per_1k == pytest.approx(2.5)
    finally:
        reset_default_registry()


def test_cost_rates_from_catalog_unknown_provider_returns_none():
    rates = cost_rates_from_catalog("ghost", "x")
    assert rates is None


def test_cost_rates_from_catalog_unknown_model_returns_none():
    reset_default_registry()
    try:
        rates = cost_rates_from_catalog("anthropic", "not-a-model")
        assert rates is None
    finally:
        reset_default_registry()


def test_cost_rates_from_catalog_uses_provided_registry():
    """Custom registry path lets tests stay hermetic."""
    reg = ProviderRegistry()
    reg.register(
        ProviderInfo(
            name="local",
            env_key=None,
            auth_kind="none",
            models={
                "tiny": ModelInfo(
                    id="tiny",
                    family="local",
                    cost_per_1m_input_tokens=0.1,
                    cost_per_1m_output_tokens=0.2,
                )
            },
            default_model="tiny",
        )
    )
    rates = cost_rates_from_catalog("local", "tiny", registry=reg)
    assert rates is not None
    assert rates.in_cents_per_1k == pytest.approx(0.01)
    assert rates.out_cents_per_1k == pytest.approx(0.02)


# ---------------------------------------------------------------------------
# Integration with estimate_cost_cents
# ---------------------------------------------------------------------------


def test_estimate_uses_cached_rate_when_present():
    """Cached input portion bills at the cached rate, not the wire rate."""
    rates = CostRates(
        in_cents_per_1k=0.5,
        out_cents_per_1k=2.5,
        cached_in_cents_per_1k=0.05,
    )
    usage = Usage.from_call(
        input_tokens=1000,
        cached_input_tokens=400,
        output_tokens=100,
    )
    cost = estimate_cost_cents(usage, rates)
    # 600 uncached @ 0.5/1k = 0.30c
    # 400 cached @ 0.05/1k = 0.02c
    # 100 output @ 2.5/1k = 0.25c
    assert cost == pytest.approx(0.30 + 0.02 + 0.25)


def test_estimate_catalog_round_trip_for_opus():
    reset_default_registry()
    try:
        rates = cost_rates_from_catalog("anthropic", "claude-opus-4-7")
        assert rates is not None
        usage = Usage.from_call(
            input_tokens=10_000,
            cached_input_tokens=4_000,
            output_tokens=1_000,
        )
        cost = estimate_cost_cents(usage, rates)
        # 6_000 uncached @ 0.5c/1k = 3.0c
        # 4_000 cached @ 0.05c/1k = 0.2c
        # 1_000 output @ 2.5c/1k = 2.5c
        assert cost == pytest.approx(3.0 + 0.2 + 2.5)
    finally:
        reset_default_registry()


def test_estimate_unknown_model_skips_billing_gracefully():
    """The catalog returns None — caller is expected to skip billing."""
    rates = cost_rates_from_catalog("anthropic", "ghost-model")
    assert rates is None
    # Caller branches on this:
    cost = 0.0 if rates is None else estimate_cost_cents(Usage(), rates)
    assert cost == 0.0
