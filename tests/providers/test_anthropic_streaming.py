"""Tests for Anthropic SSE streaming (Phase 3)."""

from __future__ import annotations

import json
from io import BytesIO
from unittest.mock import MagicMock, patch

import pytest

from brain.providers.anthropic_messages import AnthropicMessagesProvider

pytestmark = [pytest.mark.integration]


def _sse_line(event_type: str, data: dict) -> bytes:
    return f"data: {json.dumps({'type': event_type, **data})}\n".encode()


def _make_sse_response(events: list[dict]) -> BytesIO:
    lines: list[bytes] = []
    for ev in events:
        etype = ev.pop("_type")
        lines.append(_sse_line(etype, ev))
    return BytesIO(b"".join(lines))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _provider() -> AnthropicMessagesProvider:
    p = AnthropicMessagesProvider()
    p.api_key = "sk-test"
    return p


# ---------------------------------------------------------------------------
# Text delta streaming
# ---------------------------------------------------------------------------


def test_generate_stream_text_delta():
    events = [
        {"_type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hello"}},
        {"_type": "content_block_delta", "delta": {"type": "text_delta", "text": " world"}},
    ]
    response = _make_sse_response(events)
    mock_resp = MagicMock()
    mock_resp.__enter__ = lambda s: response
    mock_resp.__exit__ = MagicMock(return_value=False)

    with patch("urllib.request.urlopen", return_value=mock_resp):
        result = list(
            _provider().generate_stream(
                messages=[{"role": "user", "content": "hi"}],
                tools=[],
            )
        )

    text_events = [e for e in result if e.type == "text_delta"]
    assert len(text_events) == 2
    assert text_events[0].text == "Hello"
    assert text_events[1].text == " world"
    assert result[-1].type == "done"


def test_generate_stream_done_event_is_last():
    events = [
        {"_type": "content_block_delta", "delta": {"type": "text_delta", "text": "hi"}},
    ]
    response = _make_sse_response(events)
    mock_resp = MagicMock()
    mock_resp.__enter__ = lambda s: response
    mock_resp.__exit__ = MagicMock(return_value=False)

    with patch("urllib.request.urlopen", return_value=mock_resp):
        result = list(
            _provider().generate_stream(
                messages=[{"role": "user", "content": "hi"}],
                tools=[],
            )
        )

    assert result[-1].type == "done"


# ---------------------------------------------------------------------------
# Tool call streaming
# ---------------------------------------------------------------------------


def test_generate_stream_tool_call():
    events_raw: list[bytes] = []
    # content_block_start with tool_use
    events_raw.append(
        f"data: {json.dumps({'type': 'content_block_start', 'content_block': {'type': 'tool_use', 'id': 'toolu_01', 'name': 'calculator'}})}\n".encode()  # noqa: E501
    )
    # input_json_delta parts
    _pj1 = '{"x":'
    events_raw.append(
        f"data: {json.dumps({'type': 'content_block_delta', 'delta': {'type': 'input_json_delta', 'partial_json': _pj1}})}\n".encode()  # noqa: E501
    )
    events_raw.append(
        f"data: {json.dumps({'type': 'content_block_delta', 'delta': {'type': 'input_json_delta', 'partial_json': '42}'}})}\n".encode()  # noqa: E501
    )
    # content_block_stop
    events_raw.append(f"data: {json.dumps({'type': 'content_block_stop'})}\n".encode())
    response = BytesIO(b"".join(events_raw))

    mock_resp = MagicMock()
    mock_resp.__enter__ = lambda s: response
    mock_resp.__exit__ = MagicMock(return_value=False)

    with patch("urllib.request.urlopen", return_value=mock_resp):
        result = list(
            _provider().generate_stream(
                messages=[{"role": "user", "content": "calc"}],
                tools=[{"type": "function", "name": "calculator", "description": "calc"}],
            )
        )

    tool_events = [e for e in result if e.type == "tool_call_start"]
    assert len(tool_events) == 1
    tc = tool_events[0].tool_call
    assert tc is not None
    assert tc.id == "toolu_01"
    assert tc.name == "calculator"
    assert tc.arguments == {"x": 42}


# ---------------------------------------------------------------------------
# Malformed JSON resilience
# ---------------------------------------------------------------------------


def test_generate_stream_handles_malformed_json_lines():
    lines = (
        b"data: not-json-at-all\n"
        b'data: {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "ok"}}\n'
    )
    response = BytesIO(lines)
    mock_resp = MagicMock()
    mock_resp.__enter__ = lambda s: response
    mock_resp.__exit__ = MagicMock(return_value=False)

    with patch("urllib.request.urlopen", return_value=mock_resp):
        result = list(
            _provider().generate_stream(
                messages=[{"role": "user", "content": "hi"}],
                tools=[],
            )
        )

    text_events = [e for e in result if e.type == "text_delta"]
    assert len(text_events) == 1
    assert text_events[0].text == "ok"


def test_generate_stream_skips_empty_data_lines():
    lines = (
        b"event: message_start\n"
        b"data: \n"
        b'data: {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "hi"}}\n'
    )
    response = BytesIO(lines)
    mock_resp = MagicMock()
    mock_resp.__enter__ = lambda s: response
    mock_resp.__exit__ = MagicMock(return_value=False)

    with patch("urllib.request.urlopen", return_value=mock_resp):
        result = list(
            _provider().generate_stream(
                messages=[{"role": "user", "content": "hi"}],
                tools=[],
            )
        )

    assert any(e.type == "text_delta" for e in result)


# ---------------------------------------------------------------------------
# generate() stream=True warning
# ---------------------------------------------------------------------------


def test_generate_with_stream_true_warns(caplog):
    """generate() called with stream=True should log a warning and not crash."""
    import logging

    provider = _provider()
    mock_body = {
        "content": [{"type": "text", "text": "hi"}],
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }

    with patch("urllib.request.urlopen") as mock_urlopen:
        mock_resp = MagicMock()
        mock_resp.__enter__ = lambda s: MagicMock(read=lambda: json.dumps(mock_body).encode())
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_resp

        with caplog.at_level(logging.WARNING, logger="brain.providers.anthropic_messages"):
            provider.generate(
                messages=[{"role": "user", "content": "hi"}],
                tools=[],
                stream=True,
            )

    assert any("generate_stream" in r.message for r in caplog.records)
