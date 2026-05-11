"""Tests for GeminiProvider.generate_stream()."""

from __future__ import annotations

import json
from io import BytesIO
from unittest.mock import MagicMock, patch

import pytest

pytestmark = [pytest.mark.slow]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _sse_line(chunk: dict) -> bytes:
    """Encode a dict as an SSE data line."""
    return f"data: {json.dumps(chunk)}\n".encode()


def _text_chunk(text: str, input_tokens: int = 0, output_tokens: int = 0) -> dict:
    chunk: dict = {"candidates": [{"content": {"role": "model", "parts": [{"text": text}]}}]}
    if input_tokens or output_tokens:
        chunk["usageMetadata"] = {
            "promptTokenCount": input_tokens,
            "candidatesTokenCount": output_tokens,
        }
    return chunk


def _fn_call_chunk(name: str, args: dict) -> dict:
    return {
        "candidates": [
            {
                "content": {
                    "role": "model",
                    "parts": [{"functionCall": {"name": name, "args": args}}],
                }
            }
        ]
    }


def _make_response(*chunks: dict) -> MagicMock:
    """Build a mock urllib response that streams SSE lines."""
    body = b"".join(_sse_line(c) for c in chunks)
    mock_resp = MagicMock()
    mock_resp.__enter__ = lambda s: BytesIO(body)
    mock_resp.__exit__ = MagicMock(return_value=False)
    return mock_resp


def _provider():
    from brain.providers.gemini_rest import GeminiProvider

    p = GeminiProvider.__new__(GeminiProvider)
    p.model = "gemini-2.0-flash"
    p.api_key = "test-key"
    p.api_base = "https://generativelanguage.googleapis.com/v1beta"
    p.max_tokens = 2048
    return p


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestGeminiGenerateStream:
    def _stream(self, *chunks):
        """Helper: run generate_stream() against mock chunks."""
        body = b"".join(_sse_line(c) for c in chunks)
        with patch("urllib.request.urlopen") as mock_open:
            mock_open.return_value.__enter__ = lambda s: BytesIO(body)
            mock_open.return_value.__exit__ = MagicMock(return_value=False)
            return list(
                _provider().generate_stream(messages=[{"role": "user", "content": "hi"}], tools=[])
            )

    def test_text_deltas_emitted(self):
        events = self._stream(
            _text_chunk("Hello "),
            _text_chunk("world"),
        )
        text_events = [e for e in events if e.type == "text_delta"]
        assert [e.text for e in text_events] == ["Hello ", "world"]

    def test_done_event_is_last(self):
        events = self._stream(_text_chunk("ok"))
        assert events[-1].type == "done"

    def test_token_counts_from_usage_metadata(self):
        events = self._stream(
            _text_chunk("answer", input_tokens=30, output_tokens=12),
        )
        done = next(e for e in events if e.type == "done")
        assert done.input_tokens == 30
        assert done.output_tokens == 12

    def test_token_counts_on_separate_final_chunk(self):
        """usageMetadata may arrive on a chunk with no candidates (final flush)."""
        final = {"usageMetadata": {"promptTokenCount": 8, "candidatesTokenCount": 4}}
        events = self._stream(_text_chunk("hi"), final)
        done = next(e for e in events if e.type == "done")
        assert done.input_tokens == 8
        assert done.output_tokens == 4
        assert done.usage_available is True

    def test_thinking_and_cache_counts_from_usage_metadata(self):
        final = {
            "usageMetadata": {
                "promptTokenCount": 100,
                "candidatesTokenCount": 20,
                "thoughtsTokenCount": 80,
                "cachedContentTokenCount": 40,
            }
        }
        events = self._stream(_text_chunk("hi"), final)
        done = next(e for e in events if e.type == "done")
        assert done.input_tokens == 100
        assert done.output_tokens == 100
        assert done.cache_read_tokens == 40
        assert done.cost_usd > 0.0

    def test_tool_call_emitted(self):
        events = self._stream(
            _fn_call_chunk("get_weather", {"city": "London"}),
        )
        tc_events = [e for e in events if e.type == "tool_call_start"]
        assert len(tc_events) == 1
        tc = tc_events[0].tool_call
        assert tc.name == "get_weather"
        assert tc.arguments == {"city": "London"}
        assert tc.id.startswith("call_")

    def test_multiple_tool_calls(self):
        events = self._stream(
            _fn_call_chunk("search", {"q": "foo"}),
            _fn_call_chunk("calc", {"expr": "1+1"}),
        )
        names = [e.tool_call.name for e in events if e.type == "tool_call_start"]
        assert names == ["search", "calc"]

    def test_stream_url_uses_streamGenerateContent(self):
        with patch("urllib.request.urlopen") as mock_open:
            mock_open.return_value.__enter__ = lambda s: BytesIO(b"")
            mock_open.return_value.__exit__ = MagicMock(return_value=False)
            list(
                _provider().generate_stream(messages=[{"role": "user", "content": "hi"}], tools=[])
            )
        req = mock_open.call_args[0][0]
        assert "streamGenerateContent" in req.full_url

    def test_stream_url_includes_sse_alt_param(self):
        with patch("urllib.request.urlopen") as mock_open:
            mock_open.return_value.__enter__ = lambda s: BytesIO(b"")
            mock_open.return_value.__exit__ = MagicMock(return_value=False)
            list(
                _provider().generate_stream(messages=[{"role": "user", "content": "hi"}], tools=[])
            )
        req = mock_open.call_args[0][0]
        assert "alt=sse" in req.full_url

    def test_empty_stream_yields_only_done(self):
        events = self._stream()
        assert len(events) == 1
        assert events[0].type == "done"

    def test_malformed_json_lines_skipped(self):
        good = _sse_line(_text_chunk("ok"))
        bad = b"data: {not-json\n"
        body = bad + good
        with patch("urllib.request.urlopen") as mock_open:
            mock_open.return_value.__enter__ = lambda s: BytesIO(body)
            mock_open.return_value.__exit__ = MagicMock(return_value=False)
            events = list(
                _provider().generate_stream(messages=[{"role": "user", "content": "hi"}], tools=[])
            )
        assert any(e.type == "text_delta" and e.text == "ok" for e in events)

    def test_429_raises_rate_limit_error(self):
        import urllib.error

        from brain.errors import RateLimitError

        with patch("urllib.request.urlopen") as mock_open:
            exc = urllib.error.HTTPError(
                url="", code=429, msg="Too Many Requests", hdrs=None, fp=None
            )
            exc.read = lambda: b"rate limited"
            mock_open.side_effect = exc
            with pytest.raises(RateLimitError):
                list(
                    _provider().generate_stream(
                        messages=[{"role": "user", "content": "hi"}], tools=[]
                    )
                )

    def test_500_raises_provider_unavailable(self):
        import urllib.error

        from brain.errors import ProviderUnavailableError

        with patch("urllib.request.urlopen") as mock_open:
            exc = urllib.error.HTTPError(url="", code=500, msg="Server Error", hdrs=None, fp=None)
            exc.read = lambda: b"internal error"
            mock_open.side_effect = exc
            with pytest.raises(ProviderUnavailableError):
                list(
                    _provider().generate_stream(
                        messages=[{"role": "user", "content": "hi"}], tools=[]
                    )
                )

    def test_zero_tokens_when_no_usage_metadata(self):
        events = self._stream(_text_chunk("hi"))
        done = next(e for e in events if e.type == "done")
        assert done.input_tokens == 0
        assert done.output_tokens == 0
        assert done.usage_available is False
