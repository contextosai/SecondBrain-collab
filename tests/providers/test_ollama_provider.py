"""Tests for the Ollama LLM provider.

All tests are offline — no live Ollama daemon is required. The ollama.Client
is patched at the module level via pytest fixtures.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

# The ollama package backs this provider and is an opt-in extra ([ollama]); the
# offline tests patch ollama.Client, which still requires the module to import.
# Skip the whole file when it is absent so the slim install collects cleanly.
pytest.importorskip("ollama")

from brain.providers.ollama import (  # noqa: E402
    DEFAULT_OLLAMA_HOST,
    DEFAULT_OLLAMA_MODEL,
    DEFAULT_OLLAMA_TIMEOUT,
    OllamaProvider,
    _parse_tool_calls,
    _to_ollama_messages,
    _to_ollama_tool,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_chunk(
    content: str = "Hello",
    tool_calls=None,
    input_tokens: int = 10,
    output_tokens: int = 20,
    done: bool = True,
):
    """Build a single mock Ollama streaming chunk.

    generate() now always uses stream=True internally, so chat() must return
    an iterable of chunks.  Use [_make_chunk(...)] for single-response mocks.
    """
    msg = SimpleNamespace(content=content, tool_calls=tool_calls or [])
    return SimpleNamespace(
        message=msg, prompt_eval_count=input_tokens, eval_count=output_tokens, done=done
    )


# Alias kept for backwards-compat within this file.
_make_response = _make_chunk


def _make_fn_tc(name: str, arguments: dict):
    """Build a mock Ollama tool-call object."""
    fn = SimpleNamespace(name=name, arguments=arguments)
    return SimpleNamespace(function=fn)


@pytest.fixture()
def mock_client():
    """Patch ollama.Client so no real daemon is needed.

    Client is imported lazily inside _get_client(), so we patch the
    source module (ollama.Client) rather than a module-level attribute.
    """
    with patch("ollama.Client") as MockCls:
        instance = MagicMock()
        MockCls.return_value = instance
        yield instance


# ---------------------------------------------------------------------------
# Initialisation & properties
# ---------------------------------------------------------------------------


class TestInit:
    def test_default_model(self):
        p = OllamaProvider()
        assert p.model_id == DEFAULT_OLLAMA_MODEL

    def test_explicit_model(self):
        p = OllamaProvider(model="llama3.1:8b")
        assert p.model_id == "llama3.1:8b"

    def test_env_model(self, monkeypatch):
        monkeypatch.setenv("SB_OLLAMA_MODEL", "mistral:7b")
        p = OllamaProvider()
        assert p.model_id == "mistral:7b"

    def test_env_beats_model_arg(self, monkeypatch):
        # Env var wins so --provider ollama works even when the router passes a
        # cloud model name (e.g. "claude-sonnet-4-6") that Ollama doesn't have.
        monkeypatch.setenv("SB_OLLAMA_MODEL", "mistral:7b")
        p = OllamaProvider(model="claude-sonnet-4-6")
        assert p.model_id == "mistral:7b"

    def test_default_host(self):
        p = OllamaProvider()
        assert p.host == DEFAULT_OLLAMA_HOST

    def test_explicit_host(self):
        p = OllamaProvider(host="http://192.168.1.10:11434")
        assert p.host == "http://192.168.1.10:11434"

    def test_env_host(self, monkeypatch):
        monkeypatch.setenv("SB_OLLAMA_HOST", "http://remote:11434")
        p = OllamaProvider()
        assert p.host == "http://remote:11434"

    def test_name_property(self):
        assert OllamaProvider(model="qwen3.5:9b").name == "ollama:qwen3.5:9b"

    def test_name_reflects_model(self):
        assert OllamaProvider(model="gemma3:4b").name == "ollama:gemma3:4b"

    def test_default_timeout(self):
        p = OllamaProvider()
        assert p.timeout_s == DEFAULT_OLLAMA_TIMEOUT

    def test_env_timeout(self, monkeypatch):
        monkeypatch.setenv("SB_OLLAMA_TIMEOUT", "300")
        p = OllamaProvider()
        assert p.timeout_s == 300


# ---------------------------------------------------------------------------
# generate() — text responses
# ---------------------------------------------------------------------------


class TestTimeout:
    def test_client_created_with_timeout(self):
        """Client must always be created with an explicit timeout — never hang."""
        with patch("ollama.Client") as MockCls:
            MockCls.return_value = MagicMock()
            MockCls.return_value.chat.return_value = [_make_chunk("ok")]
            p = OllamaProvider()
            p.generate(messages=[{"role": "user", "content": "hi"}], tools=[])
        _, init_kwargs = MockCls.call_args
        assert "timeout" in init_kwargs
        assert init_kwargs["timeout"] > 0

    def test_generate_timeout_propagated_to_client(self):
        """timeout_s from generate() is forwarded to the Client constructor."""
        with patch("ollama.Client") as MockCls:
            MockCls.return_value = MagicMock()
            MockCls.return_value.chat.return_value = [_make_chunk("ok")]
            p = OllamaProvider()
            p.generate(messages=[{"role": "user", "content": "hi"}], tools=[], timeout_s=60)
        _, init_kwargs = MockCls.call_args
        assert init_kwargs["timeout"] == 60.0

    def test_client_recreated_when_timeout_changes(self):
        """Changing timeout_s between calls gets a fresh Client with the new value."""
        with patch("ollama.Client") as MockCls:
            MockCls.return_value = MagicMock()
            MockCls.return_value.chat.return_value = [_make_chunk("ok")]
            p = OllamaProvider()
            p.generate(messages=[{"role": "user", "content": "a"}], tools=[], timeout_s=30)
            p.generate(messages=[{"role": "user", "content": "b"}], tools=[], timeout_s=90)
        assert MockCls.call_count == 2
        timeouts = [call[1]["timeout"] for call in MockCls.call_args_list]
        assert timeouts == [30.0, 90.0]

    def test_client_reused_when_timeout_unchanged(self):
        with patch("ollama.Client") as MockCls:
            MockCls.return_value = MagicMock()
            MockCls.return_value.chat.return_value = [_make_chunk("ok")]
            p = OllamaProvider()
            p.generate(messages=[{"role": "user", "content": "a"}], tools=[], timeout_s=60)
            p.generate(messages=[{"role": "user", "content": "b"}], tools=[], timeout_s=60)
        assert MockCls.call_count == 1  # client reused


class TestGenerate:
    def test_basic_text_response(self, mock_client):
        mock_client.chat.return_value = [_make_chunk("Paris is the capital.")]
        result = OllamaProvider().generate(
            messages=[{"role": "user", "content": "Capital of France?"}], tools=[]
        )
        assert result.text == "Paris is the capital."
        assert result.tool_calls == []

    def test_token_counts_propagated(self, mock_client):
        mock_client.chat.return_value = [_make_chunk("x", input_tokens=42, output_tokens=17)]
        result = OllamaProvider().generate(messages=[{"role": "user", "content": "hi"}], tools=[])
        assert result.input_tokens == 42
        assert result.output_tokens == 17

    def test_missing_token_counts_default_to_zero(self, mock_client):
        resp = _make_chunk("hi")
        del resp.prompt_eval_count  # simulate Ollama not returning token counts
        del resp.eval_count
        mock_client.chat.return_value = [resp]
        result = OllamaProvider().generate(messages=[{"role": "user", "content": "hi"}], tools=[])
        assert result.input_tokens == 0
        assert result.output_tokens == 0

    def test_tools_omitted_when_empty(self, mock_client):
        mock_client.chat.return_value = [_make_chunk("ok")]
        OllamaProvider().generate(messages=[{"role": "user", "content": "x"}], tools=[])
        kwargs = mock_client.chat.call_args[1]
        assert "tools" not in kwargs

    def test_tools_converted_and_passed(self, mock_client):
        mock_client.chat.return_value = [_make_chunk("ok")]
        internal_tool = {
            "type": "function",
            "name": "search",
            "description": "Search the web",
            "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
        }
        OllamaProvider().generate(
            messages=[{"role": "user", "content": "search"}], tools=[internal_tool]
        )
        kwargs = mock_client.chat.call_args[1]
        assert "tools" in kwargs
        assert kwargs["tools"][0]["function"]["name"] == "search"

    def test_model_name_passed_to_client(self, mock_client):
        mock_client.chat.return_value = [_make_chunk("ok")]
        OllamaProvider(model="phi3:mini").generate(
            messages=[{"role": "user", "content": "hi"}], tools=[]
        )
        kwargs = mock_client.chat.call_args[1]
        assert kwargs["model"] == "phi3:mini"


# ---------------------------------------------------------------------------
# generate() — tool call parsing
# ---------------------------------------------------------------------------


class TestToolCallParsing:
    def test_single_tool_call(self, mock_client):
        mock_client.chat.return_value = [
            _make_chunk(content="", tool_calls=[_make_fn_tc("get_weather", {"city": "London"})])
        ]
        result = OllamaProvider().generate(messages=[{"role": "user", "content": "?"}], tools=[])
        assert len(result.tool_calls) == 1
        tc = result.tool_calls[0]
        assert tc.name == "get_weather"
        assert tc.arguments == {"city": "London"}
        assert tc.id.startswith("call_")

    def test_multiple_tool_calls(self, mock_client):
        mock_client.chat.return_value = [
            _make_chunk(
                content="",
                tool_calls=[
                    _make_fn_tc("search", {"q": "foo"}),
                    _make_fn_tc("calc", {"expr": "1+1"}),
                ],
            )
        ]
        result = OllamaProvider().generate(messages=[{"role": "user", "content": "?"}], tools=[])
        assert len(result.tool_calls) == 2
        assert result.tool_calls[0].name == "search"
        assert result.tool_calls[1].name == "calc"

    def test_tool_call_ids_are_unique(self, mock_client):
        mock_client.chat.return_value = [
            _make_chunk(
                content="",
                tool_calls=[_make_fn_tc("a", {}), _make_fn_tc("b", {})],
            )
        ]
        result = OllamaProvider().generate(messages=[{"role": "user", "content": "?"}], tools=[])
        ids = [tc.id for tc in result.tool_calls]
        assert ids[0] != ids[1]


# ---------------------------------------------------------------------------
# generate_stream()
# ---------------------------------------------------------------------------


class TestGenerateStream:
    def test_yields_text_deltas_and_done(self, mock_client):
        chunks = [
            SimpleNamespace(message=SimpleNamespace(content="Hello "), done=False),
            SimpleNamespace(message=SimpleNamespace(content="world!"), done=True),
        ]
        mock_client.chat.return_value = iter(chunks)
        events = list(
            OllamaProvider().generate_stream(messages=[{"role": "user", "content": "hi"}], tools=[])
        )
        types = [e.type for e in events]
        assert "text_delta" in types
        assert types[-1] == "done"

    def test_empty_content_chunks_skipped(self, mock_client):
        chunks = [
            SimpleNamespace(message=SimpleNamespace(content=""), done=False),
            SimpleNamespace(message=SimpleNamespace(content="Result"), done=True),
        ]
        mock_client.chat.return_value = iter(chunks)
        events = list(
            OllamaProvider().generate_stream(messages=[{"role": "user", "content": "hi"}], tools=[])
        )
        text_events = [e for e in events if e.type == "text_delta"]
        assert len(text_events) == 1
        assert text_events[0].text == "Result"

    def test_stream_passes_tools(self, mock_client):
        mock_client.chat.return_value = iter(
            [SimpleNamespace(message=SimpleNamespace(content="ok"), done=True)]
        )
        tool = {"type": "function", "name": "x", "description": "y", "parameters": {}}
        list(
            OllamaProvider().generate_stream(
                messages=[{"role": "user", "content": "hi"}], tools=[tool]
            )
        )
        kwargs = mock_client.chat.call_args[1]
        assert "tools" in kwargs
        assert kwargs["stream"] is True


# ---------------------------------------------------------------------------
# _to_ollama_messages()
# ---------------------------------------------------------------------------


class TestMessageConversion:
    def test_system_user_assistant_pass_through(self):
        msgs = [
            {"role": "system", "content": "You are helpful."},
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi!"},
        ]
        result = _to_ollama_messages(msgs)
        assert result[0] == {"role": "system", "content": "You are helpful."}
        assert result[1] == {"role": "user", "content": "Hello"}
        assert result[2] == {"role": "assistant", "content": "Hi!"}

    def test_tool_role_passed_through(self):
        msgs = [{"role": "tool", "content": "42", "tool_call_id": "abc"}]
        result = _to_ollama_messages(msgs)
        assert result[0]["role"] == "tool"
        assert result[0]["content"] == "42"

    def test_assistant_tool_calls_converted(self):
        msgs = [
            {
                "role": "assistant_tool_calls",
                "tool_calls": [{"name": "search", "arguments": {"q": "test"}}],
            }
        ]
        result = _to_ollama_messages(msgs)
        assert result[0]["role"] == "assistant"
        assert result[0]["tool_calls"][0]["function"]["name"] == "search"
        assert result[0]["tool_calls"][0]["function"]["arguments"] == {"q": "test"}

    def test_consecutive_user_messages_merged(self):
        msgs = [
            {"role": "user", "content": "Part 1"},
            {"role": "user", "content": "Part 2"},
        ]
        result = _to_ollama_messages(msgs)
        assert len(result) == 1
        assert "Part 1" in result[0]["content"]
        assert "Part 2" in result[0]["content"]

    def test_tool_messages_not_merged(self):
        msgs = [
            {"role": "tool", "content": "result1"},
            {"role": "tool", "content": "result2"},
        ]
        result = _to_ollama_messages(msgs)
        assert len(result) == 2

    def test_unknown_role_dropped(self):
        msgs = [{"role": "unknown_role", "content": "x"}]
        result = _to_ollama_messages(msgs)
        assert result == []


# ---------------------------------------------------------------------------
# _to_ollama_tool()
# ---------------------------------------------------------------------------


class TestToolConversion:
    def test_internal_format_converted(self):
        tool = {
            "type": "function",
            "name": "search",
            "description": "Search the web",
            "parameters": {"type": "object", "properties": {"q": {"type": "string"}}},
        }
        out = _to_ollama_tool(tool)
        assert out["type"] == "function"
        assert out["function"]["name"] == "search"
        assert out["function"]["description"] == "Search the web"
        assert "q" in out["function"]["parameters"]["properties"]

    def test_already_wrapped_passes_through(self):
        tool = {
            "type": "function",
            "function": {"name": "x", "description": "y", "parameters": {}},
        }
        out = _to_ollama_tool(tool)
        assert out is tool  # same object, no copy

    def test_missing_fields_default_to_empty(self):
        out = _to_ollama_tool({"type": "function"})
        assert out["function"]["name"] == ""
        assert out["function"]["description"] == ""
        assert out["function"]["parameters"] == {}


# ---------------------------------------------------------------------------
# _parse_tool_calls() unit tests
# ---------------------------------------------------------------------------


class TestParseToolCalls:
    def test_empty_list(self):
        msg = SimpleNamespace(tool_calls=[])
        assert _parse_tool_calls(msg) == []

    def test_none_tool_calls(self):
        msg = SimpleNamespace(tool_calls=None)
        assert _parse_tool_calls(msg) == []

    def test_tc_without_function_skipped(self):
        msg = SimpleNamespace(tool_calls=[SimpleNamespace(function=None)])
        assert _parse_tool_calls(msg) == []

    def test_json_string_arguments_parsed(self):
        fn = SimpleNamespace(name="calc", arguments='{"x": 1}')
        msg = SimpleNamespace(tool_calls=[SimpleNamespace(function=fn)])
        result = _parse_tool_calls(msg)
        assert result[0].arguments == {"x": 1}

    def test_invalid_json_arguments_wrapped(self):
        fn = SimpleNamespace(name="bad", arguments="not-json{{{")
        msg = SimpleNamespace(tool_calls=[SimpleNamespace(function=fn)])
        result = _parse_tool_calls(msg)
        assert "_raw" in result[0].arguments


# ---------------------------------------------------------------------------
# Provider registration
# ---------------------------------------------------------------------------


class TestProviderRegistration:
    def test_make_provider_ollama(self):
        from brain.providers import make_provider

        p = make_provider("ollama", "qwen3.5:9b")
        assert isinstance(p, OllamaProvider)
        assert p.model_id == "qwen3.5:9b"

    def test_ollama_in_known_providers(self):
        from brain.providers.router import _KNOWN_PROVIDERS

        assert "ollama" in _KNOWN_PROVIDERS

    def test_model_router_accepts_ollama_override(self):
        from brain.providers.router import ModelRouter

        router = ModelRouter(override_provider="ollama")
        assert router._override_provider == "ollama"


# ---------------------------------------------------------------------------
# Model catalog
# ---------------------------------------------------------------------------


class TestModelCatalog:
    def test_list_ollama_models_success(self):
        from brain.providers.model_catalog import list_ollama_models

        fake_model = SimpleNamespace(model="qwen3.5:9b")
        fake_response = SimpleNamespace(models=[fake_model])
        with patch("ollama.Client") as MockCls:
            MockCls.return_value.list.return_value = fake_response
            catalog = list_ollama_models()

        assert catalog.provider == "ollama"
        assert "qwen3.5:9b" in catalog.models
        assert catalog.error is None

    def test_list_ollama_models_import_error(self):
        from brain.providers.model_catalog import list_ollama_models

        with patch.dict(sys.modules, {"ollama": None}):
            catalog = list_ollama_models()

        assert catalog.error is not None
        assert "ollama" in catalog.error.lower()

    def test_list_ollama_models_connection_error(self):
        from brain.providers.model_catalog import list_ollama_models

        with patch("ollama.Client") as MockCls:
            MockCls.return_value.list.side_effect = ConnectionRefusedError("no daemon")
            catalog = list_ollama_models()

        assert catalog.error is not None

    def test_list_provider_models_routes_to_ollama(self):
        from brain.providers.model_catalog import list_provider_models

        fake_model = SimpleNamespace(model="llama3.1:8b")
        fake_response = SimpleNamespace(models=[fake_model])
        with patch("ollama.Client") as MockCls:
            MockCls.return_value.list.return_value = fake_response
            catalog = list_provider_models("ollama")

        assert catalog.provider == "ollama"
        assert "llama3.1:8b" in catalog.models
