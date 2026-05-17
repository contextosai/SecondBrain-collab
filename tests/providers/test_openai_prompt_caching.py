"""Tests for OpenAI prompt-cache routing via ``prompt_cache_key``.

OpenAI's automatic prompt cache routes requests with matching prefixes to the
same cache slot. Setting ``prompt_cache_key`` makes the routing deterministic
across the load-balanced API fleet — without it, identical prefixes may land
on different backends and miss the cache.
"""

from __future__ import annotations

from brain.providers.openai_compatible import OpenAICompatibleProvider
from brain.providers.provider_registry import get_provider_spec


def _provider(name: str = "openai") -> OpenAICompatibleProvider:
    spec = get_provider_spec(name)
    assert spec is not None
    p = OpenAICompatibleProvider(spec, model="gpt-4o-mini")
    p.api_key = "sk-test"
    return p


# ---------------------------------------------------------------------------
# Key derivation
# ---------------------------------------------------------------------------


def test_openai_native_sets_prompt_cache_key():
    payload = _provider("openai")._build_payload(
        messages=[
            {"role": "system", "content": "static system", "cache_stable": True},
            {"role": "user", "content": "hello"},
        ],
        tools=[],
        tool_choice="auto",
        stream=False,
        response_format=None,
        response_schema=None,
    )
    assert "prompt_cache_key" in payload
    assert len(payload["prompt_cache_key"]) == 32  # truncated sha256


def test_prompt_cache_key_stable_across_dynamic_changes():
    """Same stable prefix → same cache key, even when user message changes."""
    base = [{"role": "system", "content": "static system", "cache_stable": True}]
    p = _provider("openai")
    k1 = p._build_payload(
        messages=base + [{"role": "user", "content": "first question"}],
        tools=[],
        tool_choice="auto",
        stream=False,
        response_format=None,
        response_schema=None,
    )["prompt_cache_key"]
    k2 = p._build_payload(
        messages=base + [{"role": "user", "content": "totally different second question"}],
        tools=[],
        tool_choice="auto",
        stream=False,
        response_format=None,
        response_schema=None,
    )["prompt_cache_key"]
    assert k1 == k2


def test_prompt_cache_key_differs_when_stable_prefix_changes():
    p = _provider("openai")
    k1 = p._build_payload(
        messages=[
            {"role": "system", "content": "prompt A", "cache_stable": True},
            {"role": "user", "content": "q"},
        ],
        tools=[],
        tool_choice="auto",
        stream=False,
        response_format=None,
        response_schema=None,
    )["prompt_cache_key"]
    k2 = p._build_payload(
        messages=[
            {"role": "system", "content": "prompt B", "cache_stable": True},
            {"role": "user", "content": "q"},
        ],
        tools=[],
        tool_choice="auto",
        stream=False,
        response_format=None,
        response_schema=None,
    )["prompt_cache_key"]
    assert k1 != k2


def test_prompt_cache_key_incorporates_tools():
    p = _provider("openai")
    base_messages = [
        {"role": "system", "content": "same", "cache_stable": True},
        {"role": "user", "content": "q"},
    ]
    k1 = p._build_payload(
        messages=base_messages,
        tools=[{"type": "function", "name": "alpha", "description": "a"}],
        tool_choice="auto",
        stream=False,
        response_format=None,
        response_schema=None,
    )["prompt_cache_key"]
    k2 = p._build_payload(
        messages=base_messages,
        tools=[{"type": "function", "name": "beta", "description": "b"}],
        tool_choice="auto",
        stream=False,
        response_format=None,
        response_schema=None,
    )["prompt_cache_key"]
    assert k1 != k2


def test_falls_back_to_first_system_when_no_stable_flag():
    """Backward compat: legacy callers without cache_stable still get a key."""
    payload = _provider("openai")._build_payload(
        messages=[
            {"role": "system", "content": "legacy system"},
            {"role": "user", "content": "q"},
        ],
        tools=[],
        tool_choice="auto",
        stream=False,
        response_format=None,
        response_schema=None,
    )
    assert "prompt_cache_key" in payload


# ---------------------------------------------------------------------------
# Non-OpenAI families must NOT receive the field (avoid 400s on strict
# OpenAI-compatible servers like Groq/Mistral that reject unknown params)
# ---------------------------------------------------------------------------


def test_groq_does_not_get_prompt_cache_key():
    payload = _provider("groq")._build_payload(
        messages=[
            {"role": "system", "content": "static", "cache_stable": True},
            {"role": "user", "content": "hi"},
        ],
        tools=[],
        tool_choice="auto",
        stream=False,
        response_format=None,
        response_schema=None,
    )
    assert "prompt_cache_key" not in payload


def test_fireworks_does_not_get_prompt_cache_key():
    payload = _provider("fireworks")._build_payload(
        messages=[
            {"role": "system", "content": "static", "cache_stable": True},
            {"role": "user", "content": "hi"},
        ],
        tools=[],
        tool_choice="auto",
        stream=False,
        response_format=None,
        response_schema=None,
    )
    assert "prompt_cache_key" not in payload


def test_azure_openai_does_get_prompt_cache_key():
    """Azure OpenAI inherits the same prompt-cache routing primitive."""
    payload = _provider("azure")._build_payload(
        messages=[
            {"role": "system", "content": "static", "cache_stable": True},
            {"role": "user", "content": "hi"},
        ],
        tools=[],
        tool_choice="auto",
        stream=False,
        response_format=None,
        response_schema=None,
    )
    assert "prompt_cache_key" in payload
