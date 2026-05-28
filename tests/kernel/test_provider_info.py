"""Tests for the typed provider/model info dataclasses."""

from __future__ import annotations

import pytest

from brain.kernel.provider_info import (
    ModelCapabilities,
    ModelInfo,
    ProviderInfo,
    ProviderRetryPolicy,
)


# ---------------------------------------------------------------------------
# ModelCapabilities
# ---------------------------------------------------------------------------


def test_model_capabilities_defaults_are_safe_minimum():
    caps = ModelCapabilities()
    # Streaming + tool use ON by default — covers every modern chat
    # model. Everything else off — opt-in.
    assert caps.streaming is True
    assert caps.tool_use is True
    assert caps.parallel_tool_use is True
    assert caps.json_mode is True
    assert caps.vision is False
    assert caps.thinking is False
    assert caps.prompt_caching is False
    assert caps.web_search is False
    assert caps.structured_output is False


def test_model_capabilities_frozen():
    caps = ModelCapabilities()
    with pytest.raises(Exception):
        caps.vision = True  # type: ignore[misc]


def test_model_capabilities_to_dict_round_trip():
    caps = ModelCapabilities(vision=True, thinking=True)
    d = caps.to_dict()
    assert d["vision"] is True
    assert d["thinking"] is True
    # Stable presence of every field — consumers can rely on full
    # key set for serialisation.
    assert set(d.keys()) >= {
        "vision",
        "streaming",
        "thinking",
        "tool_use",
        "parallel_tool_use",
        "json_mode",
        "structured_output",
        "prompt_caching",
        "web_search",
    }


# ---------------------------------------------------------------------------
# ProviderRetryPolicy
# ---------------------------------------------------------------------------


def test_retry_policy_defaults_are_pinned():
    policy = ProviderRetryPolicy()
    # Pinned defaults — changing them is a deliberate API change because
    # downstream callers rely on these baselines.
    assert policy.request_max_retries == 4
    assert policy.stream_max_retries == 4
    assert policy.stream_idle_timeout_ms == 300_000


def test_retry_policy_frozen():
    policy = ProviderRetryPolicy()
    with pytest.raises(Exception):
        policy.request_max_retries = 99  # type: ignore[misc]


# ---------------------------------------------------------------------------
# ModelInfo
# ---------------------------------------------------------------------------


def test_model_info_matches_canonical_id_case_insensitive():
    m = ModelInfo(id="claude-opus-4-7", family="opus")
    assert m.matches("claude-opus-4-7")
    assert m.matches("CLAUDE-OPUS-4-7")
    assert m.matches("  Claude-Opus-4-7  ")
    assert not m.matches("claude-sonnet")
    assert not m.matches("")
    assert not m.matches("   ")


def test_model_info_matches_aliases():
    m = ModelInfo(id="claude-opus-4-7", family="opus", aliases=("opus", "claude-opus-4-7[1m]"))
    assert m.matches("opus")
    assert m.matches("OPUS")
    assert m.matches("claude-opus-4-7[1m]")
    assert not m.matches("sonnet")


def test_model_info_costs_default_to_none():
    m = ModelInfo(id="x", family="x")
    assert m.cost_per_1m_input_tokens is None
    assert m.cost_per_1m_output_tokens is None
    assert m.cost_per_1m_cached_input_tokens is None


def test_model_info_frozen():
    m = ModelInfo(id="x", family="x")
    with pytest.raises(Exception):
        m.id = "y"  # type: ignore[misc]


def test_model_info_to_dict_includes_capabilities():
    m = ModelInfo(
        id="x",
        family="x",
        cost_per_1m_input_tokens=1.0,
        cost_per_1m_output_tokens=2.0,
        capabilities=ModelCapabilities(vision=True),
    )
    d = m.to_dict()
    assert d["id"] == "x"
    assert d["cost_per_1m_input_tokens"] == 1.0
    assert d["capabilities"]["vision"] is True


# ---------------------------------------------------------------------------
# ProviderInfo — lookup
# ---------------------------------------------------------------------------


def _make_provider(**overrides):
    models = {
        "claude-opus-4-7": ModelInfo(
            id="claude-opus-4-7",
            family="opus",
            cost_per_1m_input_tokens=5.0,
            cost_per_1m_cached_input_tokens=0.5,
            cost_per_1m_output_tokens=25.0,
            aliases=("opus",),
        )
    }
    defaults = {
        "name": "anthropic",
        "env_key": "ANTHROPIC_API_KEY",
        "models": models,
        "default_model": "claude-opus-4-7",
    }
    defaults.update(overrides)
    return ProviderInfo(**defaults)


def test_provider_info_get_model_by_id():
    p = _make_provider()
    m = p.get_model("claude-opus-4-7")
    assert m is not None
    assert m.id == "claude-opus-4-7"


def test_provider_info_get_model_by_alias():
    p = _make_provider()
    m = p.get_model("opus")
    assert m is not None
    assert m.id == "claude-opus-4-7"


def test_provider_info_get_model_case_insensitive():
    p = _make_provider()
    assert p.get_model("CLAUDE-OPUS-4-7") is not None
    assert p.get_model("Opus") is not None


def test_provider_info_get_model_unknown_returns_none():
    p = _make_provider()
    assert p.get_model("ghost") is None
    assert p.get_model("") is None
    assert p.get_model("   ") is None


def test_provider_info_list_models_sorted():
    p = ProviderInfo(
        name="x",
        env_key="X",
        models={
            "b": ModelInfo(id="b", family="x"),
            "a": ModelInfo(id="a", family="x"),
        },
    )
    assert p.list_models() == ["a", "b"]


# ---------------------------------------------------------------------------
# ProviderInfo — validate
# ---------------------------------------------------------------------------


def test_validate_clean_provider_returns_empty():
    p = _make_provider()
    assert p.validate() == []


def test_validate_flags_missing_default_model():
    p = _make_provider(default_model="not-real")
    issues = p.validate()
    assert any("default_model" in i and "not-real" in i for i in issues)


def test_validate_flags_inverted_cache_cost():
    p = ProviderInfo(
        name="x",
        env_key="X",
        models={
            "bad": ModelInfo(
                id="bad",
                family="x",
                cost_per_1m_input_tokens=1.0,
                cost_per_1m_cached_input_tokens=2.0,  # cache more expensive than wire
                cost_per_1m_output_tokens=3.0,
            )
        },
        default_model="bad",
    )
    issues = p.validate()
    assert any("cached input" in i and ">" in i for i in issues)


def test_validate_flags_output_exceeds_context_window():
    p = ProviderInfo(
        name="x",
        env_key="X",
        models={
            "tight": ModelInfo(
                id="tight",
                family="x",
                max_context_window=1000,
                max_output_tokens=2000,
            )
        },
        default_model="tight",
    )
    issues = p.validate()
    assert any("max_output_tokens" in i and "max_context_window" in i for i in issues)


def test_validate_flags_model_key_id_disagreement():
    # Bypass dataclass freezing by constructing the mismatched dict directly.
    p = ProviderInfo(
        name="x",
        env_key="X",
        models={
            "registered-as": ModelInfo(id="real-id", family="x"),
        },
    )
    issues = p.validate()
    assert any("must match the canonical id" in i for i in issues)


def test_validate_warns_on_missing_api_key_for_api_key_auth():
    p = ProviderInfo(name="x", env_key=None, auth_kind="api_key")
    issues = p.validate()
    assert any("no env_key" in i for i in issues)


def test_validate_silent_on_none_auth_without_env_key():
    p = ProviderInfo(name="ollama", env_key=None, auth_kind="none")
    issues = p.validate()
    # No env_key warning when auth is "none".
    assert not any("no env_key" in i for i in issues)


def test_validate_returns_all_issues_at_once():
    p = ProviderInfo(
        name="",  # empty name
        env_key=None,  # warning for api_key auth
        models={
            "bad": ModelInfo(
                id="bad",
                family="x",
                cost_per_1m_input_tokens=1.0,
                cost_per_1m_cached_input_tokens=2.0,
            )
        },
        default_model="missing",
    )
    issues = p.validate()
    # Multiple distinct issues should surface in one call.
    assert len(issues) >= 3


# ---------------------------------------------------------------------------
# Equality + hashability
# ---------------------------------------------------------------------------


def test_provider_info_equality():
    a = _make_provider()
    b = _make_provider()
    assert a == b


def test_model_info_hashable_when_no_dict_fields():
    # ModelInfo has only tuple aliases — should be hashable.
    m = ModelInfo(id="x", family="x", aliases=("y", "z"))
    assert hash(m) == hash(m)
    s = {m}
    assert m in s


# ---------------------------------------------------------------------------
# Serialisation
# ---------------------------------------------------------------------------


def test_provider_info_to_dict_includes_models_and_retry():
    p = _make_provider()
    d = p.to_dict()
    assert d["name"] == "anthropic"
    assert d["default_model"] == "claude-opus-4-7"
    assert "claude-opus-4-7" in d["models"]
    assert d["models"]["claude-opus-4-7"]["family"] == "opus"
    assert "request_max_retries" in d["retry"]
