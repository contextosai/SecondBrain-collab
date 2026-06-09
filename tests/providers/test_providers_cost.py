"""Tests for provider cost estimation and model aliases."""

from __future__ import annotations

import pytest

from brain.providers.cost import MODEL_PRICING, estimate_cost_usd, estimate_cost_usd_cents
from brain.providers.model_catalog import MODEL_ALIASES, resolve_model

# ---------------------------------------------------------------------------
# estimate_cost_usd_cents
# ---------------------------------------------------------------------------


def test_estimate_cost_sonnet_input_1m():
    """claude-sonnet-4-6 costs ~300 cents for 1M input tokens."""
    cents = estimate_cost_usd_cents("claude-sonnet-4-6", input_tokens=1_000_000)
    assert cents == pytest.approx(300.0)


def test_estimate_cost_gpt4o_output_1m():
    """gpt-4o costs ~1000 cents for 1M output tokens."""
    cents = estimate_cost_usd_cents("gpt-4o", output_tokens=1_000_000)
    assert cents == pytest.approx(1000.0)


def test_estimate_cost_gpt5_mini_uses_longest_prefix():
    """gpt-5-mini must not inherit the more expensive gpt-5 base rate."""
    cents = estimate_cost_usd_cents("gpt-5-mini-2025-08-07", input_tokens=1_000_000)
    assert cents == pytest.approx(25.0)


def test_estimate_cost_gemini_25_flash_includes_cache_discount():
    cents = estimate_cost_usd_cents(
        "gemini-2.5-flash",
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        cache_read_tokens=1_000_000,
    )
    assert cents == pytest.approx(283.0)


def test_estimate_cost_provider_prefixed_model_ids():
    """Router and cloud-provider model IDs normalize to known pricing rows."""
    cases = {
        "openai/gpt-5-mini": 25.0,
        "google/gemini-2.5-flash": 30.0,
        "anthropic.claude-3-7-sonnet-v1:0": 300.0,
        "us.anthropic.claude-3-7-sonnet-v1:0": 300.0,
        "mistralai/mistral-large-2512": 50.0,
        "cohere/command-r-plus": 250.0,
        "xai/grok-3-mini": 30.0,
        "accounts/fireworks/models/gemini-2.5-flash": 30.0,
    }
    for model_id, expected_cents in cases.items():
        assert estimate_cost_usd_cents(model_id, input_tokens=1_000_000) == pytest.approx(
            expected_cents
        )


def test_estimate_cost_unknown_model_returns_zero():
    """estimate_cost_usd_cents() returns 0.0 for unknown model IDs."""
    cents = estimate_cost_usd_cents("unknown-xyz", input_tokens=999)
    assert cents == 0.0


def test_estimate_cost_usd_is_cents_divided_by_100():
    """estimate_cost_usd() equals estimate_cost_usd_cents() / 100."""
    kwargs = {"input_tokens": 500_000, "output_tokens": 100_000}
    cents = estimate_cost_usd_cents("claude-sonnet-4-6", **kwargs)
    usd = estimate_cost_usd("claude-sonnet-4-6", **kwargs)
    assert usd == pytest.approx(cents / 100)


def test_estimate_cost_prefix_matching():
    """Versioned model IDs match via prefix (e.g. claude-sonnet-4-6-20251001)."""
    versioned = estimate_cost_usd_cents("claude-sonnet-4-6-20251001", input_tokens=1_000_000)
    base = estimate_cost_usd_cents("claude-sonnet-4-6", input_tokens=1_000_000)
    assert versioned == pytest.approx(base)


def test_estimate_cost_zero_tokens():
    """Zero tokens → 0.0 cost regardless of model."""
    assert estimate_cost_usd_cents("claude-sonnet-4-6") == 0.0


def test_estimate_cost_haiku_cheaper_than_sonnet():
    """Haiku is cheaper than Sonnet per input token."""
    haiku = estimate_cost_usd_cents("claude-haiku-4-5", input_tokens=1_000_000)
    sonnet = estimate_cost_usd_cents("claude-sonnet-4-6", input_tokens=1_000_000)
    assert haiku < sonnet


# ---------------------------------------------------------------------------
# resolve_model / MODEL_ALIASES
# ---------------------------------------------------------------------------


def test_resolve_model_sonnet():
    """resolve_model('sonnet') resolves to 'claude-sonnet-4-6'."""
    assert resolve_model("sonnet") == "claude-sonnet-4-6"


def test_resolve_model_opus():
    """resolve_model('opus') resolves to the current strongest Claude default."""
    assert resolve_model("opus") == "claude-opus-4-8"


def test_resolve_model_flash_starts_with_gemini():
    """resolve_model('flash') resolves to a Gemini model."""
    resolved = resolve_model("flash")
    assert resolved.startswith("gemini")


def test_resolve_model_full_id_unchanged():
    """resolve_model() returns the input unchanged if not a known alias."""
    full_id = "already-full-id"
    assert resolve_model(full_id) == full_id


def test_resolve_model_case_insensitive():
    """resolve_model() is case-insensitive."""
    assert resolve_model("SONNET") == resolve_model("sonnet")


def test_resolve_model_qwen_coder_alias():
    """resolve_model('qwen-coder') resolves to the current Qwen Coder default."""
    assert resolve_model("qwen-coder") == "qwen3-coder-plus"


def test_all_aliases_resolve_to_strings():
    """Every entry in MODEL_ALIASES resolves to a string."""
    for alias, canonical in MODEL_ALIASES.items():
        assert isinstance(resolve_model(alias), str)


# ---------------------------------------------------------------------------
# MODEL_PRICING and PricingEntry
# ---------------------------------------------------------------------------


def test_model_pricing_has_at_least_10_entries():
    """MODEL_PRICING has at least 10 entries."""
    assert len(MODEL_PRICING) >= 10


def test_pricing_entry_fields_are_non_negative_floats():
    """All PricingEntry fields are floats >= 0."""
    for model_id, entry in MODEL_PRICING.items():
        assert isinstance(entry.input_per_mtok, float), model_id
        assert isinstance(entry.output_per_mtok, float), model_id
        assert entry.input_per_mtok >= 0, model_id
        assert entry.output_per_mtok >= 0, model_id


# ---------------------------------------------------------------------------
# 5m vs 1h cache write pricing
# ---------------------------------------------------------------------------


def test_5m_cache_write_uses_default_rate():
    """Sonnet 4.6: 5m cache write = 1.25x input = $3.75/M."""
    cents = estimate_cost_usd_cents(
        "claude-sonnet-4-6", cache_write_tokens=1_000_000, cache_write_ttl="5m"
    )
    assert cents == pytest.approx(375.0)


def test_1h_cache_write_uses_extended_rate():
    """Sonnet 4.6: 1h cache write = 2x input = $6.00/M."""
    cents = estimate_cost_usd_cents(
        "claude-sonnet-4-6", cache_write_tokens=1_000_000, cache_write_ttl="1h"
    )
    assert cents == pytest.approx(600.0)


def test_opus_1h_cache_write_is_twice_input():
    """Opus 4.7: input $5/M, 1h cache write should be $10/M (2x)."""
    cents = estimate_cost_usd_cents(
        "claude-opus-4-7", cache_write_tokens=1_000_000, cache_write_ttl="1h"
    )
    assert cents == pytest.approx(1000.0)


def test_1h_falls_back_to_5m_when_provider_has_no_1h_tier():
    """OpenAI models have no 1h tier — falls back to 5m rate (which is 0 for cache writes)."""
    cents = estimate_cost_usd_cents("gpt-4o", cache_write_tokens=1_000_000, cache_write_ttl="1h")
    # gpt-4o has cache_write_per_mtok=0 and cache_write_per_mtok_1h=0, so cost is 0.
    assert cents == pytest.approx(0.0)


def test_default_ttl_param_is_5m():
    """Omitting cache_write_ttl uses the 5m rate."""
    cents_default = estimate_cost_usd_cents("claude-sonnet-4-6", cache_write_tokens=1_000_000)
    cents_5m = estimate_cost_usd_cents(
        "claude-sonnet-4-6", cache_write_tokens=1_000_000, cache_write_ttl="5m"
    )
    assert cents_default == cents_5m
