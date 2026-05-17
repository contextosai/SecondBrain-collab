"""Tests for Bedrock Converse cachePoint placement.

Bedrock prompt caching is opt-in per request: the caller must insert
``{"cachePoint": {"type": "default"}}`` blocks into the system, tools, or
messages arrays. This provider inserts them automatically, mirroring the
Anthropic provider's breakpoint placement, so cache writes happen without
any caller changes.

Supported models (Claude family, Nova family) get cachePoints; other models
do not (Bedrock returns a validation error for unsupported models).
"""

from __future__ import annotations

import pytest

from brain.providers.bedrock_converse import BedrockConverseProvider
from brain.providers.provider_registry import get_provider_spec


def _provider(model: str = "anthropic.claude-3-5-sonnet-20241022-v2:0") -> BedrockConverseProvider:
    spec = get_provider_spec("bedrock")
    assert spec is not None
    p = BedrockConverseProvider(spec, model=model)
    p.aws_access_key_id = "AKIA-test"
    p.aws_secret_access_key = "secret-test"
    return p


# ---------------------------------------------------------------------------
# System cachePoint placement
# ---------------------------------------------------------------------------


def test_cache_point_inserted_after_last_stable_system_block():
    payload = _provider()._build_payload(
        messages=[
            {"role": "system", "content": "static base", "cache_stable": True},
            {"role": "system", "content": "today is 2026-05-17"},
            {"role": "user", "content": "hi"},
        ],
        tools=[],
        tool_choice="auto",
        response_schema=None,
        thinking_budget_tokens=0,
    )

    system = payload["system"]
    # Expected order: stable text → cachePoint → dynamic text
    assert system[0] == {"text": "static base"}
    assert system[1] == {"cachePoint": {"type": "default"}}
    assert system[2] == {"text": "today is 2026-05-17"}


def test_cache_point_falls_back_to_last_block_without_stable_flag():
    payload = _provider()._build_payload(
        messages=[
            {"role": "system", "content": "legacy single system"},
            {"role": "user", "content": "hi"},
        ],
        tools=[],
        tool_choice="auto",
        response_schema=None,
        thinking_budget_tokens=0,
    )

    system = payload["system"]
    assert system[0] == {"text": "legacy single system"}
    assert system[1] == {"cachePoint": {"type": "default"}}


# ---------------------------------------------------------------------------
# Tools cachePoint placement
# ---------------------------------------------------------------------------


def test_cache_point_appended_to_tools_list():
    payload = _provider()._build_payload(
        messages=[
            {"role": "system", "content": "sys", "cache_stable": True},
            {"role": "user", "content": "q"},
        ],
        tools=[
            {"type": "function", "name": "alpha", "description": "a"},
            {"type": "function", "name": "beta", "description": "b"},
        ],
        tool_choice="auto",
        response_schema=None,
        thinking_budget_tokens=0,
    )

    tools = payload["toolConfig"]["tools"]
    assert len(tools) == 3
    assert "toolSpec" in tools[0]
    assert "toolSpec" in tools[1]
    assert tools[2] == {"cachePoint": {"type": "default"}}


# ---------------------------------------------------------------------------
# Multi-turn tool_result cachePoint
# ---------------------------------------------------------------------------


def test_cache_point_inserted_after_last_tool_result_in_conversation():
    payload = _provider()._build_payload(
        messages=[
            {"role": "system", "content": "sys", "cache_stable": True},
            {"role": "user", "content": "q"},
            {
                "role": "assistant_tool_calls",
                "tool_calls": [{"id": "t1", "name": "calc", "arguments": {"x": 1}}],
            },
            {"role": "tool", "tool_call_id": "t1", "content": "result1"},
            {
                "role": "assistant_tool_calls",
                "tool_calls": [{"id": "t2", "name": "calc", "arguments": {"x": 2}}],
            },
            {"role": "tool", "tool_call_id": "t2", "content": "result2"},
        ],
        tools=[{"type": "function", "name": "calc", "description": "c"}],
        tool_choice="auto",
        response_schema=None,
        thinking_budget_tokens=0,
    )

    # Walk back to find the message that owns the most-recent toolResult.
    last_with_tr = None
    for msg in payload["messages"]:
        contents = msg.get("content") or []
        if any(isinstance(b, dict) and "toolResult" in b for b in contents):
            last_with_tr = msg

    assert last_with_tr is not None
    assert any(
        isinstance(b, dict) and b.get("cachePoint") == {"type": "default"}
        for b in last_with_tr["content"]
    )

    # The earlier toolResult message should NOT carry a cachePoint.
    earlier = [
        msg
        for msg in payload["messages"]
        if msg is not last_with_tr
        and any(isinstance(b, dict) and "toolResult" in b for b in msg.get("content") or [])
    ]
    for msg in earlier:
        assert not any(isinstance(b, dict) and "cachePoint" in b for b in msg.get("content", []))


# ---------------------------------------------------------------------------
# Model gating — cachePoint MUST NOT be added on unsupported models
# (Bedrock rejects unknown models with a validation error)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "model",
    [
        "anthropic.claude-3-5-sonnet-20241022-v2:0",
        "anthropic.claude-3-haiku-20240307-v1:0",
        "us.amazon.nova-pro-v1:0",
        "amazon.nova-lite-v1:0",
    ],
)
def test_supported_models_get_cache_points(model):
    payload = _provider(model)._build_payload(
        messages=[
            {"role": "system", "content": "sys", "cache_stable": True},
            {"role": "user", "content": "q"},
        ],
        tools=[{"type": "function", "name": "t", "description": "d"}],
        tool_choice="auto",
        response_schema=None,
        thinking_budget_tokens=0,
    )
    assert any("cachePoint" in b for b in payload["system"])
    assert any("cachePoint" in b for b in payload["toolConfig"]["tools"])


@pytest.mark.parametrize(
    "model",
    [
        "mistral.mistral-large-2407-v1:0",
        "ai21.jamba-1-5-large-v1:0",
        "meta.llama3-1-70b-instruct-v1:0",
    ],
)
def test_unsupported_models_skip_cache_points(model):
    payload = _provider(model)._build_payload(
        messages=[
            {"role": "system", "content": "sys", "cache_stable": True},
            {"role": "user", "content": "q"},
        ],
        tools=[{"type": "function", "name": "t", "description": "d"}],
        tool_choice="auto",
        response_schema=None,
        thinking_budget_tokens=0,
    )
    assert not any("cachePoint" in b for b in payload["system"])
    assert not any("cachePoint" in b for b in payload["toolConfig"]["tools"])


def test_env_override_forces_cache_on_unsupported_model(monkeypatch):
    monkeypatch.setenv("SB_BEDROCK_PROMPT_CACHE", "true")
    payload = _provider("mistral.mistral-large-2407-v1:0")._build_payload(
        messages=[
            {"role": "system", "content": "sys", "cache_stable": True},
            {"role": "user", "content": "q"},
        ],
        tools=[],
        tool_choice="auto",
        response_schema=None,
        thinking_budget_tokens=0,
    )
    assert any("cachePoint" in b for b in payload["system"])


def test_env_override_disables_cache_on_supported_model(monkeypatch):
    monkeypatch.setenv("SB_BEDROCK_PROMPT_CACHE", "false")
    payload = _provider()._build_payload(
        messages=[
            {"role": "system", "content": "sys", "cache_stable": True},
            {"role": "user", "content": "q"},
        ],
        tools=[],
        tool_choice="auto",
        response_schema=None,
        thinking_budget_tokens=0,
    )
    assert not any("cachePoint" in b for b in payload["system"])
