"""Tests for model-aware Anthropic request shaping.

Anthropic made breaking request-surface changes across the Claude 4.x line:
Opus 4.7/4.8 removed ``temperature``/``top_p``/``top_k`` and the legacy
``thinking={"type": "enabled", "budget_tokens": N}`` shape (both now 400).
These tests assert on the *built payload* (no network) that:

- adaptive models send ``thinking={"type": "adaptive", "display": ...}`` and
  drop ``budget_tokens`` + sampling params + the interleaved-thinking beta;
- ``effort`` is threaded into ``output_config`` for supporting models;
- older ``enabled`` models keep the legacy thinking/sampling path;
- opt-in ``strict`` constrained decoding is forwarded onto tool definitions.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from brain.providers.anthropic_messages import AnthropicMessagesProvider
from brain.providers.model_catalog import request_profile

pytestmark = [pytest.mark.integration]


def _provider(model: str = "claude-opus-4-8") -> AnthropicMessagesProvider:
    p = AnthropicMessagesProvider(model=model)
    p.api_key = "sk-test"
    return p


def _capture_payload():
    captured: list[dict] = []
    headers_seen: list[dict] = []

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self):
            return json.dumps(
                {
                    "content": [{"type": "text", "text": "ok"}],
                    "usage": {"input_tokens": 1, "output_tokens": 1},
                }
            ).encode()

    def fake_urlopen(req, timeout=60):
        captured.append(json.loads(req.data.decode("utf-8")))
        headers_seen.append({k.lower(): v for k, v in req.headers.items()})
        return _Resp()

    return fake_urlopen, captured, headers_seen


# ---------------------------------------------------------------------------
# request_profile classification table
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "model_id,thinking_mode,accepts_sampling,supports_effort,supports_max,omit_display,midconv,task_budget",
    [
        ("claude-opus-4-8", "adaptive", False, True, True, True, True, True),
        ("claude-opus-4-7", "adaptive", False, True, True, True, True, True),
        ("claude-opus-4-6", "adaptive", True, True, True, False, False, False),
        ("claude-sonnet-4-6", "adaptive", True, True, False, False, True, False),
        ("claude-opus-4-1", "enabled", True, False, False, False, False, False),
        ("anthropic.claude-opus-4-8", "adaptive", False, True, True, True, True, True),
        ("claude-opus-4-8[1m]", "adaptive", False, True, True, True, True, True),
    ],
)
def test_request_profile_table(
    model_id,
    thinking_mode,
    accepts_sampling,
    supports_effort,
    supports_max,
    omit_display,
    midconv,
    task_budget,
):
    p = request_profile(model_id)
    assert p.is_claude is True
    assert p.thinking_mode == thinking_mode
    assert p.accepts_sampling_params is accepts_sampling
    assert p.supports_effort is supports_effort
    assert p.supports_effort_max is supports_max
    assert p.thinking_display_default_omitted is omit_display
    assert p.supports_midconversation_system is midconv
    assert p.supports_task_budget is task_budget


def test_request_profile_non_claude_is_safe_legacy():
    p = request_profile("gpt-5.5")
    assert p.is_claude is False
    assert p.accepts_sampling_params is True  # legacy/permissive default
    assert p.supports_thinking is False
    assert p.supports_effort is False


def test_haiku_has_no_thinking():
    p = request_profile("claude-haiku-4-5")
    assert p.is_claude is True
    assert p.supports_thinking is False


# ---------------------------------------------------------------------------
# Opus 4.8 (adaptive) payload shaping — the 400-fix
# ---------------------------------------------------------------------------


def test_opus_4_8_uses_adaptive_thinking_and_drops_legacy_params():
    fake, captured, headers = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider("claude-opus-4-8").generate(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            thinking_budget_tokens=4000,
            temperature=0.5,
            top_p=0.9,
            top_k=40,
        )
    payload = captured[0]
    # Adaptive thinking, visible reasoning restored, NO budget_tokens.
    assert payload["thinking"] == {"type": "adaptive", "display": "summarized"}
    # Sampling params that 400 on 4.8 are dropped.
    assert "temperature" not in payload
    assert "top_p" not in payload
    assert "top_k" not in payload
    # interleaved-thinking is automatic with adaptive — not sent.
    assert "interleaved-thinking" not in headers[0]["anthropic-beta"]
    assert "prompt-caching-2024-07-31" in headers[0]["anthropic-beta"]


def test_opus_4_8_threads_effort_into_output_config():
    fake, captured, _ = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider("claude-opus-4-8").generate(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            effort="max",
        )
    assert captured[0]["output_config"]["effort"] == "max"


def test_task_budget_set_and_beta_added_on_supported_model():
    fake, captured, headers = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider("claude-opus-4-8").generate(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            task_budget=50_000,
            effort="high",
        )
    oc = captured[0]["output_config"]
    assert oc["task_budget"] == {"type": "tokens", "total": 50_000}
    assert oc["effort"] == "high"  # coexists with effort
    assert "task-budgets-2026-03-13" in headers[0]["anthropic-beta"]


def test_task_budget_clamped_to_minimum():
    fake, captured, _ = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider("claude-opus-4-8").generate(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            task_budget=5_000,
        )
    assert captured[0]["output_config"]["task_budget"]["total"] == 20_000


def test_task_budget_ignored_on_unsupported_model():
    fake, captured, headers = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider("claude-opus-4-6").generate(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            task_budget=50_000,
        )
    assert "output_config" not in captured[0] or "task_budget" not in captured[0].get(
        "output_config", {}
    )
    assert "task-budgets" not in headers[0]["anthropic-beta"]


def test_no_thinking_block_when_budget_zero():
    fake, captured, _ = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider("claude-opus-4-8").generate(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            thinking_budget_tokens=0,
        )
    assert "thinking" not in captured[0]


# ---------------------------------------------------------------------------
# Legacy enabled-thinking path preserved for older models
# ---------------------------------------------------------------------------


def test_older_model_keeps_enabled_thinking_and_sampling():
    fake, captured, headers = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider("claude-opus-4-1").generate(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            thinking_budget_tokens=4000,
            temperature=0.5,
        )
    payload = captured[0]
    assert payload["thinking"] == {"type": "enabled", "budget_tokens": 4000}
    assert payload["temperature"] == 0.5
    assert "interleaved-thinking-2025-05-14" in headers[0]["anthropic-beta"]


# ---------------------------------------------------------------------------
# Streaming path also gates sampling params
# ---------------------------------------------------------------------------


def test_streaming_drops_sampling_on_opus_4_8():
    captured: list[dict] = []

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def __iter__(self):
            yield b'data: {"type": "message_stop"}\n'

    def fake_urlopen(req, timeout=60):
        captured.append(json.loads(req.data.decode("utf-8")))
        return _Resp()

    with patch("urllib.request.urlopen", fake_urlopen):
        list(
            _provider("claude-opus-4-8").generate_stream(
                messages=[{"role": "user", "content": "hi"}],
                tools=[],
                temperature=0.7,
            )
        )
    assert "temperature" not in captured[0]


# ---------------------------------------------------------------------------
# strict tool use forwarding (P1)
# ---------------------------------------------------------------------------


def test_strict_flag_forwarded_onto_tool_definition():
    fake, captured, _ = _capture_payload()
    tools = [
        {
            "type": "function",
            "name": "lookup",
            "description": "d",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
            "strict": True,
        },
        {
            "type": "function",
            "name": "plain",
            "description": "d",
            "parameters": {"type": "object", "properties": {}},
        },
    ]
    with patch("urllib.request.urlopen", fake):
        _provider("claude-opus-4-8").generate(
            messages=[{"role": "user", "content": "hi"}],
            tools=tools,
        )
    wire = {t["name"]: t for t in captured[0]["tools"]}
    assert wire["lookup"]["strict"] is True
    assert "strict" not in wire["plain"]


def test_structured_output_tool_strict_only_when_schema_strict_shaped():
    # Strict-shaped schema → strict constrained decoding.
    fake, captured, _ = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider("claude-opus-4-8").generate(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            response_schema={
                "type": "object",
                "properties": {"answer": {"type": "string"}},
                "additionalProperties": False,
            },
        )
    out_tool = next(t for t in captured[0]["tools"] if t["name"] == "__structured_output__")
    assert out_tool["strict"] is True

    # Non-strict schema (no additionalProperties:false) → no strict flag.
    fake2, captured2, _ = _capture_payload()
    with patch("urllib.request.urlopen", fake2):
        _provider("claude-opus-4-8").generate(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            response_schema={"type": "object", "properties": {"answer": {"type": "string"}}},
        )
    out_tool2 = next(t for t in captured2[0]["tools"] if t["name"] == "__structured_output__")
    assert "strict" not in out_tool2


# ---------------------------------------------------------------------------
# Mid-conversation system channel (operator channel, cache-preserving)
# ---------------------------------------------------------------------------


def test_midconv_system_emitted_into_messages_on_supported_model():
    fake, captured, headers = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider("claude-opus-4-8").generate(
            messages=[
                {"role": "system", "content": "base prompt", "cache_stable": True},
                {"role": "user", "content": "hi"},
                {"role": "system", "content": "auto-approve enabled", "mid_conversation": True},
            ],
            tools=[],
        )
    payload = captured[0]
    # Base prompt stays in the top-level system array...
    assert any(b["text"] == "base prompt" for b in payload["system"])
    assert all("auto-approve" not in b["text"] for b in payload["system"])
    # ...the operator instruction rides inside messages[] as role:system.
    sys_msgs = [m for m in payload["messages"] if m.get("role") == "system"]
    assert sys_msgs == [{"role": "system", "content": "auto-approve enabled"}]
    assert "mid-conversation-system-2026-04-07" in headers[0]["anthropic-beta"]


def test_midconv_system_falls_back_to_system_block_on_unsupported_model():
    fake, captured, headers = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider("claude-opus-4-1").generate(
            messages=[
                {"role": "user", "content": "hi"},
                {"role": "system", "content": "operator note", "mid_conversation": True},
            ],
            tools=[],
        )
    payload = captured[0]
    # Unsupported model: the flag is ignored, content folds into system[].
    assert any(b["text"] == "operator note" for b in payload["system"])
    assert not [m for m in payload["messages"] if m.get("role") == "system"]
    assert "mid-conversation-system" not in headers[0]["anthropic-beta"]


def test_midconv_system_cannot_be_first_message():
    """A system message can't be messages[0]; it must fall back to system[]."""
    fake, captured, headers = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider("claude-opus-4-8").generate(
            messages=[
                {"role": "system", "content": "leading note", "mid_conversation": True},
                {"role": "user", "content": "hi"},
            ],
            tools=[],
        )
    payload = captured[0]
    assert any(b["text"] == "leading note" for b in payload["system"])
    assert not [m for m in payload["messages"] if m.get("role") == "system"]
    assert "mid-conversation-system" not in headers[0]["anthropic-beta"]


def test_no_midconv_beta_without_flag():
    """Plain system messages never trigger the beta (default behaviour)."""
    fake, captured, headers = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider("claude-opus-4-8").generate(
            messages=[
                {"role": "system", "content": "base"},
                {"role": "user", "content": "hi"},
            ],
            tools=[],
        )
    assert "mid-conversation-system" not in headers[0]["anthropic-beta"]
    assert not [m for m in captured[0]["messages"] if m.get("role") == "system"]
