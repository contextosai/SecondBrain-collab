"""Comprehensive tests for the refactored GeminiProvider."""

from __future__ import annotations

import json
import urllib.error
from io import BytesIO
from unittest.mock import MagicMock, patch

import pytest

from brain.errors import ProviderError, ProviderUnavailableError, RateLimitError
from brain.providers.gemini_rest import (
    DYNAMIC_THINKING_BUDGET,
    GeminiProvider,
    _coerce_tool_response,
    _last_value,
    _parse_parts,
    _validate_thinking_budget,
    supports_thinking_config,
)

pytestmark = [pytest.mark.slow]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_provider(**kwargs) -> GeminiProvider:
    p = GeminiProvider.__new__(GeminiProvider)
    p.model = kwargs.get("model", "gemini-2.0-flash")
    p.api_key = kwargs.get("api_key", "test-key")
    p.api_base = "https://generativelanguage.googleapis.com/v1beta"
    p.max_tokens = kwargs.get("max_tokens", 2048)
    return p


def _body(text="", tool_calls=None, finish_reason="STOP", input_tok=0, output_tok=0):
    """Build a minimal generateContent response body."""
    parts = []
    if text:
        parts.append({"text": text})
    for tc in tool_calls or []:
        parts.append({"functionCall": {"name": tc["name"], "args": tc["args"]}})
    return {
        "candidates": [
            {"content": {"role": "model", "parts": parts}, "finishReason": finish_reason}
        ],
        "usageMetadata": {
            "promptTokenCount": input_tok,
            "candidatesTokenCount": output_tok,
        },
    }


def _http_error(status: int, body: bytes = b"error") -> urllib.error.HTTPError:
    exc = urllib.error.HTTPError(url="", code=status, msg="", hdrs=None, fp=None)
    exc.read = lambda: body
    return exc


def _sse(*chunks) -> bytes:
    return b"".join(f"data: {json.dumps(c)}\n".encode() for c in chunks)


def _text_chunk(text, finish_reason="", input_tok=0, output_tok=0):
    chunk = {"candidates": [{"content": {"role": "model", "parts": [{"text": text}]}}]}
    if finish_reason:
        chunk["candidates"][0]["finishReason"] = finish_reason
    if input_tok or output_tok:
        chunk["usageMetadata"] = {
            "promptTokenCount": input_tok,
            "candidatesTokenCount": output_tok,
        }
    return chunk


def _fn_chunk(name, args):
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


# ---------------------------------------------------------------------------
# supports_thinking_config
# ---------------------------------------------------------------------------


class TestSupportsThinkingConfig:
    def test_thinking_in_name(self):
        assert supports_thinking_config("gemini-2.0-flash-thinking")

    def test_gemini_25_flash(self):
        assert supports_thinking_config("gemini-2.5-flash")

    def test_gemini_25_pro(self):
        assert supports_thinking_config("gemini-2.5-pro")

    def test_gemini_25_flash_lite(self):
        assert supports_thinking_config("gemini-2.5-flash-lite")

    def test_gemini_3_plus(self):
        assert supports_thinking_config("gemini-3.0-ultra")

    def test_gemini_20_flash_not_supported(self):
        assert not supports_thinking_config("gemini-2.0-flash")

    def test_gemini_15_pro_not_supported(self):
        assert not supports_thinking_config("gemini-1.5-pro")

    def test_case_insensitive(self):
        assert supports_thinking_config("Gemini-2.5-Flash")


# ---------------------------------------------------------------------------
# _validate_thinking_budget
# ---------------------------------------------------------------------------


class TestValidateThinkingBudget:
    def test_zero_always_valid(self):
        _validate_thinking_budget("gemini-2.5-flash", 0)  # no raise

    def test_dynamic_always_valid(self):
        _validate_thinking_budget("gemini-2.5-flash", DYNAMIC_THINKING_BUDGET)

    def test_within_range_valid(self):
        _validate_thinking_budget("gemini-2.5-flash", 1000)

    def test_below_min_raises(self):
        with pytest.raises(ProviderError, match="below the minimum"):
            _validate_thinking_budget("gemini-2.5-flash-lite", 100)  # min=512

    def test_above_max_raises(self):
        with pytest.raises(ProviderError, match="exceeds the maximum"):
            _validate_thinking_budget("gemini-2.5-flash", 99999)  # max=24576

    def test_unknown_model_passes(self):
        _validate_thinking_budget("some-unknown-model", 50000)

    def test_negative_non_dynamic_raises(self):
        with pytest.raises(ProviderError, match="Invalid thinking budget"):
            _validate_thinking_budget("gemini-2.5-flash", -5)


# ---------------------------------------------------------------------------
# _parse_parts
# ---------------------------------------------------------------------------


class TestParseParts:
    def test_plain_text(self):
        text, tcs = _parse_parts([{"text": "hello world"}])
        assert text == "hello world"
        assert tcs == []

    def test_multiple_text_parts_concatenated(self):
        text, tcs = _parse_parts([{"text": "foo"}, {"text": "bar"}])
        assert text == "foobar"

    def test_function_call(self):
        parts = [{"functionCall": {"name": "search", "args": {"q": "test"}}}]
        text, tcs = _parse_parts(parts)
        assert text == ""
        assert len(tcs) == 1
        assert tcs[0].name == "search"
        assert tcs[0].arguments == {"q": "test"}
        assert tcs[0].id.startswith("call_")

    def test_thought_signature_propagated(self):
        parts = [{"functionCall": {"name": "fn", "args": {}}, "thoughtSignature": "abc123"}]
        _, tcs = _parse_parts(parts)
        assert tcs[0].thought_signature == "abc123"

    def test_mixed_text_and_tool(self):
        parts = [
            {"text": "I'll call the tool"},
            {"functionCall": {"name": "tool_x", "args": {"a": 1}}},
        ]
        text, tcs = _parse_parts(parts)
        assert text == "I'll call the tool"
        assert len(tcs) == 1
        assert tcs[0].name == "tool_x"

    def test_non_dict_args_coerced(self):
        parts = [{"functionCall": {"name": "fn", "args": "raw_string"}}]
        _, tcs = _parse_parts(parts)
        assert tcs[0].arguments == {"value": "raw_string"}

    def test_empty_parts(self):
        text, tcs = _parse_parts([])
        assert text == ""
        assert tcs == []


# ---------------------------------------------------------------------------
# _coerce_tool_response
# ---------------------------------------------------------------------------


class TestCoerceToolResponse:
    def test_json_dict_passthrough(self):
        assert _coerce_tool_response('{"key": "val"}') == {"key": "val"}

    def test_plain_text_wrapped(self):
        assert _coerce_tool_response("some result") == {"result": "some result"}

    def test_json_list_wrapped(self):
        assert _coerce_tool_response("[1,2,3]") == {"result": [1, 2, 3]}

    def test_empty_string(self):
        assert _coerce_tool_response("") == {}

    def test_whitespace_only(self):
        assert _coerce_tool_response("   ") == {}


# ---------------------------------------------------------------------------
# _last_value
# ---------------------------------------------------------------------------


class TestLastValue:
    def test_returns_last_inserted(self):
        d = {"a": "first", "b": "second", "c": "third"}
        assert _last_value(d) == "third"

    def test_empty_dict(self):
        assert _last_value({}) is None

    def test_single_entry(self):
        assert _last_value({"x": "only"}) == "only"


# ---------------------------------------------------------------------------
# GeminiProvider._convert_tools
# ---------------------------------------------------------------------------


class TestConvertTools:
    def test_basic_tool(self):
        tools = [
            {
                "type": "function",
                "name": "get_weather",
                "description": "Get weather",
                "parameters": {"type": "object"},
            }
        ]
        decls = GeminiProvider._convert_tools(tools)
        assert len(decls) == 1
        assert decls[0]["name"] == "get_weather"
        assert decls[0]["description"] == "Get weather"

    def test_non_function_type_skipped(self):
        tools = [{"type": "retrieval", "name": "search"}]
        assert GeminiProvider._convert_tools(tools) == []

    def test_empty_name_skipped(self):
        tools = [{"type": "function", "name": "  ", "description": "x"}]
        assert GeminiProvider._convert_tools(tools) == []

    def test_missing_parameters_defaults_to_empty_object(self):
        tools = [{"type": "function", "name": "fn", "description": ""}]
        decls = GeminiProvider._convert_tools(tools)
        assert decls[0]["parameters"] == {"type": "object", "properties": {}}


# ---------------------------------------------------------------------------
# GeminiProvider._tool_config
# ---------------------------------------------------------------------------


class TestToolConfig:
    def test_none(self):
        cfg = GeminiProvider._tool_config("none", [])
        assert cfg == {"mode": "NONE"}

    def test_auto(self):
        cfg = GeminiProvider._tool_config("auto", [])
        assert cfg == {"mode": "AUTO"}

    def test_required_maps_to_any(self):
        cfg = GeminiProvider._tool_config("required", [])
        assert cfg == {"mode": "ANY"}

    def test_tool_colon_name(self):
        cfg = GeminiProvider._tool_config("tool:get_weather", [])
        assert cfg["mode"] == "ANY"
        assert cfg["allowedFunctionNames"] == ["get_weather"]


# ---------------------------------------------------------------------------
# GeminiProvider._convert_messages
# ---------------------------------------------------------------------------


class TestConvertMessages:
    def test_system_extracted(self):
        msgs = [{"role": "system", "content": "You are helpful."}]
        sys_parts, contents = _make_provider()._convert_messages(msgs)
        assert sys_parts == [{"text": "You are helpful."}]
        assert contents == []

    def test_user_message(self):
        msgs = [{"role": "user", "content": "Hello"}]
        _, contents = _make_provider()._convert_messages(msgs)
        assert contents[0]["role"] == "user"
        assert contents[0]["parts"] == [{"text": "Hello"}]

    def test_assistant_becomes_model(self):
        msgs = [{"role": "assistant", "content": "Hi there"}]
        _, contents = _make_provider()._convert_messages(msgs)
        assert contents[0]["role"] == "model"

    def test_assistant_tool_calls(self):
        msgs = [
            {
                "role": "assistant_tool_calls",
                "tool_calls": [{"id": "call1", "name": "search", "arguments": {"q": "foo"}}],
            }
        ]
        _, contents = _make_provider()._convert_messages(msgs)
        assert contents[0]["role"] == "model"
        assert contents[0]["parts"][0]["functionCall"]["name"] == "search"

    def test_tool_result_uses_id_to_name_mapping(self):
        msgs = [
            {
                "role": "assistant_tool_calls",
                "tool_calls": [{"id": "call1", "name": "my_tool", "arguments": {}}],
            },
            {
                "role": "tool",
                "tool_call_id": "call1",
                "content": '{"result": "done"}',
            },
        ]
        _, contents = _make_provider()._convert_messages(msgs)
        tool_result = contents[1]
        assert tool_result["role"] == "user"
        assert tool_result["parts"][0]["functionResponse"]["name"] == "my_tool"

    def test_tool_result_fallback_to_last_name(self):
        # No matching ID → falls back to the last seen function name
        msgs = [
            {
                "role": "assistant_tool_calls",
                "tool_calls": [{"id": "known_id", "name": "known_fn", "arguments": {}}],
            },
            {
                "role": "tool",
                "tool_call_id": "unknown_id",
                "content": "result",
            },
        ]
        _, contents = _make_provider()._convert_messages(msgs)
        fn_resp = contents[1]["parts"][0]["functionResponse"]
        assert fn_resp["name"] == "known_fn"

    def test_thought_signature_in_tool_call(self):
        msgs = [
            {
                "role": "assistant_tool_calls",
                "tool_calls": [
                    {"id": "c1", "name": "fn", "arguments": {}, "thought_signature": "sig_abc"}
                ],
            }
        ]
        _, contents = _make_provider()._convert_messages(msgs)
        part = contents[0]["parts"][0]
        assert part["thoughtSignature"] == "sig_abc"

    def test_empty_messages(self):
        sys_parts, contents = _make_provider()._convert_messages([])
        assert sys_parts == []
        assert contents == []


# ---------------------------------------------------------------------------
# GeminiProvider._build_payload
# ---------------------------------------------------------------------------


class TestBuildPayload:
    def test_basic_payload_structure(self):
        p = _make_provider()
        payload = p._build_payload([{"role": "user", "content": "hi"}], [], "auto")
        assert "contents" in payload
        assert "generationConfig" in payload
        assert payload["generationConfig"]["maxOutputTokens"] == 2048

    def test_system_instruction_included(self):
        p = _make_provider()
        payload = p._build_payload([{"role": "system", "content": "Be concise."}], [], "auto")
        assert "systemInstruction" in payload
        assert payload["systemInstruction"]["parts"] == [{"text": "Be concise."}]

    def test_no_system_no_systeminstruction(self):
        p = _make_provider()
        payload = p._build_payload([{"role": "user", "content": "hi"}], [], "auto")
        assert "systemInstruction" not in payload

    def test_tools_included(self):
        p = _make_provider()
        tools = [{"type": "function", "name": "fn", "description": "d", "parameters": {}}]
        payload = p._build_payload([{"role": "user", "content": "hi"}], tools, "auto")
        assert "tools" in payload
        assert "toolConfig" in payload

    def test_no_tools_no_tool_keys(self):
        p = _make_provider()
        payload = p._build_payload([{"role": "user", "content": "hi"}], [], "auto")
        assert "tools" not in payload
        assert "toolConfig" not in payload

    def test_response_schema_sets_mime_type(self):
        p = _make_provider()
        schema = {"type": "object", "properties": {"name": {"type": "string"}}}
        payload = p._build_payload(
            [{"role": "user", "content": "hi"}], [], "auto", response_schema=schema
        )
        assert payload["generationConfig"]["responseMimeType"] == "application/json"
        assert payload["generationConfig"]["responseSchema"] == schema

    def test_thinking_budget_not_set_on_non_thinking_model(self):
        p = _make_provider(model="gemini-2.0-flash")
        payload = p._build_payload(
            [{"role": "user", "content": "hi"}], [], "auto", thinking_budget_tokens=1000
        )
        assert "thinkingConfig" not in payload["generationConfig"]

    def test_thinking_budget_set_on_thinking_model(self):
        p = _make_provider(model="gemini-2.5-flash")
        payload = p._build_payload(
            [{"role": "user", "content": "hi"}], [], "auto", thinking_budget_tokens=2000
        )
        assert payload["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 2000}

    def test_dynamic_thinking_budget_passed_through(self):
        p = _make_provider(model="gemini-2.5-flash")
        payload = p._build_payload(
            [{"role": "user", "content": "hi"}],
            [],
            "auto",
            thinking_budget_tokens=DYNAMIC_THINKING_BUDGET,
        )
        assert payload["generationConfig"]["thinkingConfig"] == {"thinkingBudget": -1}

    def test_zero_thinking_budget_not_included(self):
        p = _make_provider(model="gemini-2.5-flash")
        payload = p._build_payload(
            [{"role": "user", "content": "hi"}], [], "auto", thinking_budget_tokens=0
        )
        assert "thinkingConfig" not in payload["generationConfig"]


# ---------------------------------------------------------------------------
# GeminiProvider._endpoint_url
# ---------------------------------------------------------------------------


class TestEndpointUrl:
    def test_generatecontent_url(self):
        p = _make_provider()
        url = p._endpoint_url("generateContent")
        assert "generateContent" in url
        assert "gemini-2.0-flash" in url
        assert "key=test-key" in url

    def test_stream_url_with_alt_sse(self):
        p = _make_provider()
        url = p._endpoint_url("streamGenerateContent", alt="sse")
        assert "streamGenerateContent" in url
        assert "alt=sse" in url

    def test_model_is_url_encoded(self):
        p = _make_provider(model="gemini-2.5-flash-exp-0827")
        url = p._endpoint_url("generateContent")
        assert "gemini-2.5-flash-exp-0827" in url


# ---------------------------------------------------------------------------
# GeminiProvider._parse_body — error finish reasons
# ---------------------------------------------------------------------------


class TestParseBody:
    def test_normal_text_response(self):
        p = _make_provider()
        body = _body("Paris is the capital of France.", input_tok=10, output_tok=8)
        result = p._parse_body(body)
        assert "Paris" in result.text
        assert result.input_tokens == 10
        assert result.output_tokens == 8
        assert not result.degraded

    def test_safety_finish_reason_marks_degraded(self):
        p = _make_provider()
        body = _body("", finish_reason="SAFETY")
        result = p._parse_body(body)
        assert result.degraded
        assert result.degradation_reason == "safety"
        assert result.text == ""

    def test_malformed_function_call_marks_degraded(self):
        p = _make_provider()
        body = _body("", finish_reason="MALFORMED_FUNCTION_CALL")
        result = p._parse_body(body)
        assert result.degraded

    def test_recitation_marks_degraded(self):
        p = _make_provider()
        body = _body("", finish_reason="RECITATION")
        result = p._parse_body(body)
        assert result.degraded

    def test_stop_not_degraded(self):
        p = _make_provider()
        body = _body("ok", finish_reason="STOP")
        result = p._parse_body(body)
        assert not result.degraded

    def test_tool_call_parsed(self):
        p = _make_provider()
        body = _body(tool_calls=[{"name": "search", "args": {"q": "test"}}])
        result = p._parse_body(body)
        assert len(result.tool_calls) == 1
        assert result.tool_calls[0].name == "search"

    def test_cache_read_tokens_extracted(self):
        p = _make_provider()
        body = _body("hi")
        body["usageMetadata"]["cachedContentTokenCount"] = 50
        result = p._parse_body(body)
        assert result.cache_read_tokens == 50

    def test_thinking_tokens_count_as_output_tokens(self):
        p = _make_provider(model="gemini-2.5-flash")
        body = _body("hi", input_tok=100, output_tok=25)
        body["usageMetadata"]["thoughtsTokenCount"] = 75
        result = p._parse_body(body)
        assert result.input_tokens == 100
        assert result.output_tokens == 100
        assert result.cost_usd > 0.0

    def test_total_token_count_fills_missing_candidate_tokens(self):
        p = _make_provider()
        body = _body("hi", input_tok=100, output_tok=0)
        body["usageMetadata"]["totalTokenCount"] = 140
        result = p._parse_body(body)
        assert result.output_tokens == 40

    def test_cost_usd_populated(self):
        p = _make_provider(model="gemini-2.0-flash")
        body = _body("hi", input_tok=1_000_000, output_tok=1_000_000)
        result = p._parse_body(body)
        assert result.cost_usd > 0.0

    def test_empty_candidates(self):
        p = _make_provider()
        body = {"candidates": [], "usageMetadata": {}}
        result = p._parse_body(body)
        assert result.text == ""
        assert result.tool_calls == []
        assert result.usage_available is False


# ---------------------------------------------------------------------------
# GeminiProvider.generate — HTTP layer
# ---------------------------------------------------------------------------


class TestGenerate:
    def _call(self, body_dict: dict, **kwargs):
        p = _make_provider(**kwargs)
        raw = json.dumps(body_dict).encode()
        with patch("urllib.request.urlopen") as mock_open:
            mock_open.return_value.__enter__ = lambda s: MagicMock(read=lambda: raw)
            mock_open.return_value.__exit__ = MagicMock(return_value=False)
            return p.generate(
                messages=[{"role": "user", "content": "hi"}],
                tools=[],
            )

    def test_happy_path(self):
        result = self._call(_body("hello", input_tok=5, output_tok=3))
        assert result.text == "hello"
        assert result.input_tokens == 5

    def test_429_raises_rate_limit(self):
        p = _make_provider()
        with patch("urllib.request.urlopen", side_effect=_http_error(429)):
            with pytest.raises(RateLimitError):
                p.generate(messages=[{"role": "user", "content": "hi"}], tools=[])

    def test_500_raises_unavailable(self):
        p = _make_provider()
        with patch("urllib.request.urlopen", side_effect=_http_error(500)):
            with pytest.raises(ProviderUnavailableError):
                p.generate(messages=[{"role": "user", "content": "hi"}], tools=[])

    def test_400_raises_provider_error(self):
        p = _make_provider()
        with patch("urllib.request.urlopen", side_effect=_http_error(400)):
            with pytest.raises(ProviderError):
                p.generate(messages=[{"role": "user", "content": "hi"}], tools=[])

    def test_url_error_raises_unavailable(self):
        import urllib.error

        p = _make_provider()
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("unreachable")):
            with pytest.raises(ProviderUnavailableError):
                p.generate(messages=[{"role": "user", "content": "hi"}], tools=[])

    def test_no_api_key_raises_provider_error(self):
        p = _make_provider(api_key=None)
        p.api_key = None
        with pytest.raises(ProviderError, match="GOOGLE_API_KEY"):
            p.generate(messages=[{"role": "user", "content": "hi"}], tools=[])

    def test_uses_generatecontent_endpoint(self):
        p = _make_provider()
        raw = json.dumps(_body("hi")).encode()
        with patch("urllib.request.urlopen") as mock_open:
            mock_open.return_value.__enter__ = lambda s: MagicMock(read=lambda: raw)
            mock_open.return_value.__exit__ = MagicMock(return_value=False)
            p.generate(messages=[{"role": "user", "content": "hi"}], tools=[])
        req = mock_open.call_args[0][0]
        assert "generateContent" in req.full_url
        assert "streamGenerateContent" not in req.full_url


# ---------------------------------------------------------------------------
# GeminiProvider.generate_stream — HTTP layer
# ---------------------------------------------------------------------------


class TestGenerateStream:
    def _stream(self, *chunks, provider=None):
        p = provider or _make_provider()
        body = _sse(*chunks)
        with patch("urllib.request.urlopen") as mock_open:
            mock_open.return_value.__enter__ = lambda s: BytesIO(body)
            mock_open.return_value.__exit__ = MagicMock(return_value=False)
            return list(p.generate_stream(messages=[{"role": "user", "content": "hi"}], tools=[]))

    def test_text_deltas_emitted(self):
        events = self._stream(_text_chunk("Hello "), _text_chunk("world"))
        assert [e.text for e in events if e.type == "text_delta"] == ["Hello ", "world"]

    def test_done_event_last(self):
        events = self._stream(_text_chunk("ok"))
        assert events[-1].type == "done"

    def test_tool_calls_emitted(self):
        events = self._stream(_fn_chunk("my_fn", {"x": 1}))
        tcs = [e for e in events if e.type == "tool_call_start"]
        assert len(tcs) == 1
        assert tcs[0].tool_call.name == "my_fn"

    def test_token_counts_from_usage_metadata(self):
        events = self._stream(
            _text_chunk("result", finish_reason="STOP", input_tok=20, output_tok=10)
        )
        done = next(e for e in events if e.type == "done")
        assert done.input_tokens == 20
        assert done.output_tokens == 10

    def test_usage_on_separate_final_chunk(self):
        final = {"usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 3}}
        events = self._stream(_text_chunk("hi"), final)
        done = next(e for e in events if e.type == "done")
        assert done.input_tokens == 5
        assert done.output_tokens == 3

    def test_empty_stream_yields_only_done(self):
        events = self._stream()
        assert len(events) == 1
        assert events[0].type == "done"

    def test_malformed_json_skipped(self):
        good_body = (
            b"data: {not-json}\n" + b"data: " + json.dumps(_text_chunk("ok")).encode() + b"\n"
        )
        with patch("urllib.request.urlopen") as mock_open:
            mock_open.return_value.__enter__ = lambda s: BytesIO(good_body)
            mock_open.return_value.__exit__ = MagicMock(return_value=False)
            events = list(
                _make_provider().generate_stream(
                    messages=[{"role": "user", "content": "hi"}], tools=[]
                )
            )
        assert any(e.type == "text_delta" and e.text == "ok" for e in events)

    def test_stream_uses_streamgeneratecontent(self):
        with patch("urllib.request.urlopen") as mock_open:
            mock_open.return_value.__enter__ = lambda s: BytesIO(b"")
            mock_open.return_value.__exit__ = MagicMock(return_value=False)
            list(
                _make_provider().generate_stream(
                    messages=[{"role": "user", "content": "hi"}], tools=[]
                )
            )
        req = mock_open.call_args[0][0]
        assert "streamGenerateContent" in req.full_url
        assert "alt=sse" in req.full_url

    def test_429_raises_rate_limit(self):
        with patch("urllib.request.urlopen", side_effect=_http_error(429)):
            with pytest.raises(RateLimitError):
                list(
                    _make_provider().generate_stream(
                        messages=[{"role": "user", "content": "hi"}], tools=[]
                    )
                )

    def test_500_raises_unavailable(self):
        with patch("urllib.request.urlopen", side_effect=_http_error(500)):
            with pytest.raises(ProviderUnavailableError):
                list(
                    _make_provider().generate_stream(
                        messages=[{"role": "user", "content": "hi"}], tools=[]
                    )
                )


# ---------------------------------------------------------------------------
# Full round-trip: messages → payload → response
# ---------------------------------------------------------------------------


class TestRoundTrip:
    def test_multi_turn_conversation(self):
        p = _make_provider()
        msgs = [
            {"role": "system", "content": "You are concise."},
            {"role": "user", "content": "What is 2+2?"},
            {"role": "assistant", "content": "4"},
            {"role": "user", "content": "And 3+3?"},
        ]
        payload = p._build_payload(msgs, [], "auto")
        assert payload["systemInstruction"]["parts"] == [{"text": "You are concise."}]
        # system excluded from contents
        assert all(c["role"] in {"user", "model"} for c in payload["contents"])
        assert len(payload["contents"]) == 3

    def test_tool_use_round_trip(self):
        p = _make_provider()
        msgs = [
            {"role": "user", "content": "What's the weather?"},
            {
                "role": "assistant_tool_calls",
                "tool_calls": [{"id": "c1", "name": "get_weather", "arguments": {"city": "NYC"}}],
            },
            {
                "role": "tool",
                "tool_call_id": "c1",
                "content": '{"temp": 72, "unit": "F"}',
            },
        ]
        payload = p._build_payload(msgs, [], "auto")
        # Should have: user, model (tool_call), user (tool_result)
        assert len(payload["contents"]) == 3
        fn_resp = payload["contents"][2]["parts"][0]["functionResponse"]
        assert fn_resp["name"] == "get_weather"
        assert fn_resp["response"] == {"temp": 72, "unit": "F"}
