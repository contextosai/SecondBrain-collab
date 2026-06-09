"""Tests for Anthropic prompt-caching cache_control placement.

Covers the cache breakpoints applied by ``AnthropicMessagesProvider`` to
maximise cache hit rate across agentic loop turns:

- last system block carries cache_control
- last tool definition carries cache_control
- last tool_result block carries cache_control
- prompt-caching beta header is preserved when thinking is enabled
- the request stays within Anthropic's 4-breakpoint per-request limit
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from brain.providers.anthropic_messages import AnthropicMessagesProvider

pytestmark = [pytest.mark.integration]


def _provider() -> AnthropicMessagesProvider:
    p = AnthropicMessagesProvider()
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


def _count_breakpoints(payload: dict) -> int:
    count = 0
    for tool in payload.get("tools") or []:
        if isinstance(tool, dict) and "cache_control" in tool:
            count += 1
    system = payload.get("system")
    if isinstance(system, list):
        for block in system:
            if isinstance(block, dict) and "cache_control" in block:
                count += 1
    for msg in payload.get("messages") or []:
        for block in msg.get("content") or []:
            if isinstance(block, dict) and "cache_control" in block:
                count += 1
    return count


# ---------------------------------------------------------------------------
# System block caching
# ---------------------------------------------------------------------------


def test_system_cache_control_on_last_block():
    """The last system block (not the first) should carry cache_control."""
    fake, captured, _ = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider().generate(
            messages=[
                {"role": "system", "content": "static instructions"},
                {"role": "system", "content": "session-specific context"},
                {"role": "user", "content": "hi"},
            ],
            tools=[],
        )

    payload = captured[0]
    assert isinstance(payload["system"], list)
    assert len(payload["system"]) == 2
    # The breakpoint covers everything up to and including the block it lives on,
    # so placing it on the LAST block caches the full system prefix.
    assert "cache_control" not in payload["system"][0]
    assert payload["system"][1]["cache_control"] == {"type": "ephemeral"}


def test_cache_stable_anchors_breakpoint_on_marked_block():
    """cache_stable=True pins the breakpoint, even with later dynamic blocks.

    This is the load-bearing case for agentic loops: the static system prompt
    is marked stable, while runtime metadata (today's date, retrieved context)
    rotates per turn. Without the flag, cache_control would land on the last
    dynamic block and write a new cache slot every turn (zero hit rate).
    """
    fake, captured, _ = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider().generate(
            messages=[
                {"role": "system", "content": "static base prompt", "cache_stable": True},
                {"role": "system", "content": "today is 2026-05-17"},
                {"role": "system", "content": "retrieved context for this turn"},
                {"role": "user", "content": "hi"},
            ],
            tools=[],
        )

    sysb = captured[0]["system"]
    assert len(sysb) == 3
    assert sysb[0]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in sysb[1]
    assert "cache_control" not in sysb[2]


def test_cache_stable_uses_last_marked_when_multiple_stable():
    fake, captured, _ = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider().generate(
            messages=[
                {"role": "system", "content": "base", "cache_stable": True},
                {"role": "system", "content": "tools manifest", "cache_stable": True},
                {"role": "system", "content": "today is 2026-05-17"},
                {"role": "user", "content": "hi"},
            ],
            tools=[],
        )

    sysb = captured[0]["system"]
    assert "cache_control" not in sysb[0]
    assert sysb[1]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in sysb[2]


def test_single_system_block_gets_cache_control():
    fake, captured, _ = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider().generate(
            messages=[
                {"role": "system", "content": "you are helpful"},
                {"role": "user", "content": "hi"},
            ],
            tools=[],
        )

    payload = captured[0]
    assert payload["system"][0]["cache_control"] == {"type": "ephemeral"}


# ---------------------------------------------------------------------------
# Tool caching
# ---------------------------------------------------------------------------


def test_tools_cache_control_on_last_tool():
    """The last tool gets cache_control so the whole tools prefix is cached."""
    fake, captured, _ = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider().generate(
            messages=[{"role": "user", "content": "calc"}],
            tools=[
                {"type": "function", "name": "alpha", "description": "a"},
                {"type": "function", "name": "beta", "description": "b"},
                {"type": "function", "name": "gamma", "description": "c"},
            ],
        )

    tools = captured[0]["tools"]
    assert len(tools) == 3
    assert "cache_control" not in tools[0]
    assert "cache_control" not in tools[1]
    assert tools[2]["cache_control"] == {"type": "ephemeral"}


def test_empty_tools_list_has_no_cache_control():
    fake, captured, _ = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider().generate(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
        )

    # Tools key omitted entirely when none provided — nothing to validate other
    # than that we did not crash trying to attach cache_control to nothing.
    assert "tools" not in captured[0] or captured[0]["tools"] == []


# ---------------------------------------------------------------------------
# Multi-turn tool_result caching
# ---------------------------------------------------------------------------


def test_last_tool_result_gets_cache_control():
    """In an agentic loop, the most recent tool_result carries cache_control."""
    fake, captured, _ = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider().generate(
            messages=[
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "calc 1+1"},
                {
                    "role": "assistant_tool_calls",
                    "tool_calls": [{"id": "t1", "name": "calc", "arguments": {"x": 2}}],
                },
                {"role": "tool", "tool_call_id": "t1", "content": "2"},
                {
                    "role": "assistant_tool_calls",
                    "tool_calls": [{"id": "t2", "name": "calc", "arguments": {"x": 3}}],
                },
                {"role": "tool", "tool_call_id": "t2", "content": "3"},
            ],
            tools=[{"type": "function", "name": "calc", "description": "c"}],
        )

    payload = captured[0]
    tool_results: list[dict] = []
    for msg in payload["messages"]:
        for block in msg.get("content", []):
            if isinstance(block, dict) and block.get("type") == "tool_result":
                tool_results.append(block)

    assert len(tool_results) == 2
    assert "cache_control" not in tool_results[0]
    assert tool_results[1]["cache_control"] == {"type": "ephemeral"}


def test_no_tool_results_means_no_message_cache_control():
    fake, captured, _ = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider().generate(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
        )

    for msg in captured[0]["messages"]:
        for block in msg.get("content", []):
            assert "cache_control" not in block


# ---------------------------------------------------------------------------
# 4-breakpoint limit
# ---------------------------------------------------------------------------


def test_breakpoints_stay_within_anthropic_limit():
    """Anthropic permits up to 4 cache breakpoints per request. We use 3."""
    fake, captured, _ = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider().generate(
            messages=[
                {"role": "system", "content": "sys A"},
                {"role": "system", "content": "sys B"},
                {"role": "user", "content": "q"},
                {
                    "role": "assistant_tool_calls",
                    "tool_calls": [{"id": "t1", "name": "tool_a", "arguments": {}}],
                },
                {"role": "tool", "tool_call_id": "t1", "content": "result1"},
                {
                    "role": "assistant_tool_calls",
                    "tool_calls": [{"id": "t2", "name": "tool_b", "arguments": {}}],
                },
                {"role": "tool", "tool_call_id": "t2", "content": "result2"},
            ],
            tools=[
                {"type": "function", "name": "tool_a", "description": "a"},
                {"type": "function", "name": "tool_b", "description": "b"},
            ],
        )

    assert _count_breakpoints(captured[0]) <= 4


# ---------------------------------------------------------------------------
# Beta header preservation when thinking is enabled
# ---------------------------------------------------------------------------


def test_prompt_caching_beta_preserved_with_thinking():
    """Thinking must not clobber the prompt-caching beta header.

    The current default model uses adaptive thinking, which enables
    interleaved thinking automatically (no beta header) — so only the
    prompt-caching beta is asserted there. Older ``enabled``-thinking models
    still carry the explicit interleaved-thinking beta; both paths must keep
    prompt-caching.
    """
    # Adaptive default model: prompt-caching survives, no interleaved beta.
    fake, _, headers = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider().generate(
            messages=[{"role": "user", "content": "think"}],
            tools=[],
            thinking_budget_tokens=4000,
        )
    header = headers[0].get("anthropic-beta", "")
    assert "prompt-caching" in header

    # Legacy enabled-thinking model carries both betas.
    fake2, _, headers2 = _capture_payload()
    legacy = AnthropicMessagesProvider(model="claude-opus-4-1")
    legacy.api_key = "sk-test"
    with patch("urllib.request.urlopen", fake2):
        legacy.generate(
            messages=[{"role": "user", "content": "think"}],
            tools=[],
            thinking_budget_tokens=4000,
        )
    header2 = headers2[0].get("anthropic-beta", "")
    assert "prompt-caching" in header2
    assert "interleaved-thinking" in header2


def test_prompt_caching_beta_set_without_thinking():
    fake, _, headers = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider().generate(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
        )

    header = headers[0].get("anthropic-beta", "")
    assert "prompt-caching" in header


# ---------------------------------------------------------------------------
# 1-hour extended-TTL support (SB_ANTHROPIC_CACHE_TTL=1h)
# ---------------------------------------------------------------------------


def test_default_ttl_omits_ttl_field(monkeypatch):
    monkeypatch.delenv("SB_ANTHROPIC_CACHE_TTL", raising=False)
    fake, captured, headers = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider().generate(
            messages=[
                {"role": "system", "content": "sys", "cache_stable": True},
                {"role": "user", "content": "hi"},
            ],
            tools=[{"type": "function", "name": "t", "description": "d"}],
        )

    # 5m is the default and is signalled by *omitting* the ttl field.
    assert captured[0]["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert captured[0]["tools"][0]["cache_control"] == {"type": "ephemeral"}
    assert "extended-cache-ttl" not in headers[0].get("anthropic-beta", "")


def test_1h_ttl_attaches_ttl_field_and_beta_header(monkeypatch):
    monkeypatch.setenv("SB_ANTHROPIC_CACHE_TTL", "1h")
    fake, captured, headers = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider().generate(
            messages=[
                {"role": "system", "content": "sys", "cache_stable": True},
                {"role": "user", "content": "hi"},
            ],
            tools=[{"type": "function", "name": "t", "description": "d"}],
        )

    sys_block = captured[0]["system"][0]
    tool_block = captured[0]["tools"][0]
    assert sys_block["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
    assert tool_block["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
    header = headers[0].get("anthropic-beta", "")
    assert "extended-cache-ttl-2025-04-11" in header
    # Existing prompt-caching beta still present.
    assert "prompt-caching" in header


def test_1h_ttl_applies_to_tool_result_blocks_too(monkeypatch):
    monkeypatch.setenv("SB_ANTHROPIC_CACHE_TTL", "1h")
    fake, captured, _ = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider().generate(
            messages=[
                {"role": "system", "content": "sys", "cache_stable": True},
                {"role": "user", "content": "calc"},
                {
                    "role": "assistant_tool_calls",
                    "tool_calls": [{"id": "t1", "name": "calc", "arguments": {}}],
                },
                {"role": "tool", "tool_call_id": "t1", "content": "result"},
            ],
            tools=[{"type": "function", "name": "calc", "description": "c"}],
        )

    # Walk the conversation to find the tool_result.
    tr = None
    for msg in captured[0]["messages"]:
        for block in msg.get("content", []):
            if isinstance(block, dict) and block.get("type") == "tool_result":
                tr = block
    assert tr is not None
    assert tr["cache_control"] == {"type": "ephemeral", "ttl": "1h"}


def test_invalid_ttl_env_value_falls_back_to_5m(monkeypatch):
    monkeypatch.setenv("SB_ANTHROPIC_CACHE_TTL", "nonsense")
    fake, captured, headers = _capture_payload()
    with patch("urllib.request.urlopen", fake):
        _provider().generate(
            messages=[
                {"role": "system", "content": "sys", "cache_stable": True},
                {"role": "user", "content": "hi"},
            ],
            tools=[],
        )

    assert captured[0]["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "extended-cache-ttl" not in headers[0].get("anthropic-beta", "")


# ---------------------------------------------------------------------------
# Streaming path inherits the same cache_control placement
# ---------------------------------------------------------------------------


def test_stream_path_attaches_cache_control():
    """generate_stream() uses the same converters, so cache_control flows through."""
    from io import BytesIO
    from unittest.mock import MagicMock

    captured: list[dict] = []

    def fake_urlopen(req, timeout=60):
        captured.append(json.loads(req.data.decode("utf-8")))
        mock = MagicMock()
        mock.__enter__ = lambda s: BytesIO(b"")
        mock.__exit__ = MagicMock(return_value=False)
        return mock

    with patch("urllib.request.urlopen", fake_urlopen):
        list(
            _provider().generate_stream(
                messages=[
                    {"role": "system", "content": "sys"},
                    {"role": "user", "content": "hi"},
                ],
                tools=[{"type": "function", "name": "t", "description": "d"}],
            )
        )

    payload = captured[0]
    assert payload["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert payload["tools"][0]["cache_control"] == {"type": "ephemeral"}
