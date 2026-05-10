"""Tests for OpenAI Responses API streaming and ProviderChain.generate_stream()."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from brain.providers.base import StreamEvent


# ---------------------------------------------------------------------------
# Helpers — fake OpenAI SDK event objects
# ---------------------------------------------------------------------------


def _evt(event_type: str, **kwargs) -> SimpleNamespace:
    return SimpleNamespace(type=event_type, **kwargs)


def _text_delta(text: str) -> SimpleNamespace:
    return _evt("response.output_text.delta", delta=text)


def _fn_args_delta(item_id: str, delta: str) -> SimpleNamespace:
    return _evt("response.function_call_arguments.delta", item_id=item_id, delta=delta)


def _output_item_added(item_id: str, call_id: str, name: str) -> SimpleNamespace:
    item = SimpleNamespace(type="function_call", id=item_id, call_id=call_id, name=name)
    return _evt("response.output_item.added", item=item)


def _output_item_done(item_id: str, name: str, arguments: str) -> SimpleNamespace:
    item = SimpleNamespace(type="function_call", id=item_id, name=name, arguments=arguments)
    return _evt("response.output_item.done", item=item)


def _response_completed(
    input_tokens: int = 0,
    output_tokens: int = 0,
    cached_tokens: int = 0,
) -> SimpleNamespace:
    usage = SimpleNamespace(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        input_tokens_details=SimpleNamespace(cached_tokens=cached_tokens),
    )
    response = SimpleNamespace(usage=usage)
    return _evt("response.completed", response=response)


@pytest.fixture()
def mock_openai_client():
    """Patch openai.OpenAI so no real API key or network call is needed."""
    with patch("openai.OpenAI") as MockCls:
        instance = MagicMock()
        MockCls.return_value = instance
        yield instance


# ---------------------------------------------------------------------------
# OpenAIResponsesProvider.generate_stream()
# ---------------------------------------------------------------------------


class TestOpenAIGenerateStream:
    def test_text_deltas_emitted(self, mock_openai_client):
        from brain.providers.openai_responses import OpenAIResponsesProvider

        events = [
            _text_delta("Hello"),
            _text_delta(", world!"),
            _response_completed(input_tokens=5, output_tokens=3),
        ]
        mock_openai_client.responses.create.return_value = iter(events)

        p = OpenAIResponsesProvider.__new__(OpenAIResponsesProvider)
        p.model = "gpt-5-mini"
        p.api_key = "sk-test"

        result = list(p.generate_stream(messages=[{"role": "user", "content": "hi"}], tools=[]))
        text_events = [e for e in result if e.type == "text_delta"]
        assert [e.text for e in text_events] == ["Hello", ", world!"]

    def test_done_event_is_last(self, mock_openai_client):
        from brain.providers.openai_responses import OpenAIResponsesProvider

        mock_openai_client.responses.create.return_value = iter(
            [
                _text_delta("ok"),
                _response_completed(),
            ]
        )
        p = OpenAIResponsesProvider.__new__(OpenAIResponsesProvider)
        p.model = "gpt-5-mini"
        p.api_key = "sk-test"

        result = list(p.generate_stream(messages=[{"role": "user", "content": "hi"}], tools=[]))
        assert result[-1].type == "done"

    def test_token_counts_from_response_completed(self, mock_openai_client):
        from brain.providers.openai_responses import OpenAIResponsesProvider

        mock_openai_client.responses.create.return_value = iter(
            [
                _text_delta("answer"),
                _response_completed(input_tokens=42, output_tokens=17),
            ]
        )
        p = OpenAIResponsesProvider.__new__(OpenAIResponsesProvider)
        p.model = "gpt-5-mini"
        p.api_key = "sk-test"

        result = list(p.generate_stream(messages=[{"role": "user", "content": "hi"}], tools=[]))
        done = next(e for e in result if e.type == "done")
        assert done.input_tokens == 42
        assert done.output_tokens == 17

    def test_cached_tokens_from_response_completed(self, mock_openai_client):
        from brain.providers.openai_responses import OpenAIResponsesProvider

        mock_openai_client.responses.create.return_value = iter(
            [
                _text_delta("answer"),
                _response_completed(input_tokens=42, output_tokens=17, cached_tokens=11),
            ]
        )
        p = OpenAIResponsesProvider.__new__(OpenAIResponsesProvider)
        p.model = "gpt-4o-mini"
        p.api_key = "sk-test"

        result = list(p.generate_stream(messages=[{"role": "user", "content": "hi"}], tools=[]))
        done = next(e for e in result if e.type == "done")
        assert done.cache_read_tokens == 11
        assert done.cost_usd > 0.0
        assert done.usage_available is True

    def test_tool_call_assembled_from_deltas(self, mock_openai_client):
        from brain.providers.openai_responses import OpenAIResponsesProvider

        events = [
            _output_item_added("i1", "call_abc", "get_weather"),
            _fn_args_delta("i1", '{"city":'),
            _fn_args_delta("i1", '"London"}'),
            _output_item_done("i1", "get_weather", '{"city":"London"}'),
            _response_completed(),
        ]
        mock_openai_client.responses.create.return_value = iter(events)
        p = OpenAIResponsesProvider.__new__(OpenAIResponsesProvider)
        p.model = "gpt-5-mini"
        p.api_key = "sk-test"

        result = list(
            p.generate_stream(messages=[{"role": "user", "content": "weather?"}], tools=[])
        )
        tc_events = [e for e in result if e.type == "tool_call_start"]
        assert len(tc_events) == 1
        tc = tc_events[0].tool_call
        assert tc.name == "get_weather"
        assert tc.arguments == {"city": "London"}
        assert tc.id == "call_abc"

    def test_multiple_tool_calls(self, mock_openai_client):
        from brain.providers.openai_responses import OpenAIResponsesProvider

        events = [
            _output_item_added("i1", "call_1", "search"),
            _fn_args_delta("i1", '{"q":"foo"}'),
            _output_item_done("i1", "search", '{"q":"foo"}'),
            _output_item_added("i2", "call_2", "calc"),
            _fn_args_delta("i2", '{"expr":"1+1"}'),
            _output_item_done("i2", "calc", '{"expr":"1+1"}'),
            _response_completed(),
        ]
        mock_openai_client.responses.create.return_value = iter(events)
        p = OpenAIResponsesProvider.__new__(OpenAIResponsesProvider)
        p.model = "gpt-5-mini"
        p.api_key = "sk-test"

        result = list(
            p.generate_stream(messages=[{"role": "user", "content": "do things"}], tools=[])
        )
        tc_names = [e.tool_call.name for e in result if e.type == "tool_call_start"]
        assert tc_names == ["search", "calc"]

    def test_no_response_completed_still_yields_done(self, mock_openai_client):
        """Stream without response.completed should still yield done with zero tokens."""
        from brain.providers.openai_responses import OpenAIResponsesProvider

        mock_openai_client.responses.create.return_value = iter([_text_delta("hi")])
        p = OpenAIResponsesProvider.__new__(OpenAIResponsesProvider)
        p.model = "gpt-5-mini"
        p.api_key = "sk-test"

        result = list(p.generate_stream(messages=[{"role": "user", "content": "hi"}], tools=[]))
        done = next((e for e in result if e.type == "done"), None)
        assert done is not None
        assert done.input_tokens == 0
        assert done.output_tokens == 0

    def test_stream_flag_set_on_create_call(self, mock_openai_client):
        from brain.providers.openai_responses import OpenAIResponsesProvider

        mock_openai_client.responses.create.return_value = iter([_response_completed()])
        p = OpenAIResponsesProvider.__new__(OpenAIResponsesProvider)
        p.model = "gpt-5-mini"
        p.api_key = "sk-test"

        list(p.generate_stream(messages=[{"role": "user", "content": "hi"}], tools=[]))
        _, kwargs = mock_openai_client.responses.create.call_args
        assert kwargs.get("stream") is True
        assert "tools" not in kwargs
        assert "tool_choice" not in kwargs


# ---------------------------------------------------------------------------
# ProviderChain.generate_stream()
# ---------------------------------------------------------------------------


class TestProviderChainGenerateStream:
    def _make_streaming_provider(self, events: list[StreamEvent], name: str = "p1") -> MagicMock:
        p = MagicMock()
        p.name = name
        p.generate_stream.return_value = iter(events)
        return p

    def test_delegates_to_first_provider(self):
        from brain.providers import ProviderChain

        events = [
            StreamEvent(type="text_delta", text="hello"),
            StreamEvent(type="done"),
        ]
        p1 = self._make_streaming_provider(events, "p1")
        chain = ProviderChain([p1])

        result = list(chain.generate_stream(messages=[{"role": "user", "content": "hi"}], tools=[]))
        assert [e.type for e in result] == ["text_delta", "done"]
        assert result[0].text == "hello"

    def test_failover_to_second_provider_on_error(self):
        from brain.providers import ProviderChain

        p1 = MagicMock()
        p1.name = "p1"
        p1.generate_stream.side_effect = ConnectionError("p1 down")

        events = [StreamEvent(type="text_delta", text="from p2"), StreamEvent(type="done")]
        p2 = self._make_streaming_provider(events, "p2")

        chain = ProviderChain([p1, p2])
        result = list(chain.generate_stream(messages=[{"role": "user", "content": "hi"}], tools=[]))
        text_events = [e for e in result if e.type == "text_delta"]
        assert text_events[0].text == "from p2"

    def test_cooling_down_provider_skipped(self):
        from brain.providers import ProviderChain

        p1 = MagicMock()
        p1.name = "p1"
        p1.generate_stream.side_effect = ConnectionError("p1 down")

        events = [StreamEvent(type="text_delta", text="p2 answer"), StreamEvent(type="done")]
        p2 = self._make_streaming_provider(events, "p2")

        chain = ProviderChain([p1, p2])
        # First call puts p1 in cooldown
        list(chain.generate_stream(messages=[{"role": "user", "content": "a"}], tools=[]))
        # Reset p2's stream for second call
        p2.generate_stream.return_value = iter(events)
        list(chain.generate_stream(messages=[{"role": "user", "content": "b"}], tools=[]))
        assert p1.generate_stream.call_count == 1  # p1 skipped on second call

    def test_all_providers_fail_raises(self):
        from brain.providers import ProviderChain
        from brain.errors import AllProvidersFailedError

        p1 = MagicMock()
        p1.name = "p1"
        p1.generate_stream.side_effect = ConnectionError("p1 down")
        p2 = MagicMock()
        p2.name = "p2"
        p2.generate_stream.side_effect = ConnectionError("p2 down")

        chain = ProviderChain([p1, p2])
        with pytest.raises(AllProvidersFailedError):
            list(chain.generate_stream(messages=[{"role": "user", "content": "hi"}], tools=[]))

    def test_partial_stream_interruption_returns_degraded_done_event(self):
        from brain.providers import ProviderChain

        def _stream(*args, **kwargs):
            _ = (args, kwargs)
            yield StreamEvent(type="text_delta", text="partial")
            raise ConnectionError("stream dropped")

        p1 = MagicMock()
        p1.name = "p1"
        p1.generate_stream.side_effect = _stream
        p2 = self._make_streaming_provider([StreamEvent(type="text_delta", text="unused")], "p2")

        chain = ProviderChain([p1, p2])
        result = list(chain.generate_stream(messages=[{"role": "user", "content": "hi"}], tools=[]))
        assert result[0].type == "text_delta"
        assert result[0].text == "partial"
        done = result[-1]
        assert done.type == "done"
        assert done.degraded is True
        assert done.degradation_reason == "stream_interrupted"
        assert done.partial is True
        assert any(row["provider"] == "p1" for row in done.provider_failures)

    def test_done_token_counts_propagated(self):
        from brain.providers import ProviderChain

        events = [
            StreamEvent(type="text_delta", text="answer"),
            StreamEvent(type="done", input_tokens=10, output_tokens=5),
        ]
        p1 = self._make_streaming_provider(events, "p1")
        chain = ProviderChain([p1])

        result = list(chain.generate_stream(messages=[{"role": "user", "content": "hi"}], tools=[]))
        done = next(e for e in result if e.type == "done")
        assert done.input_tokens == 10
        assert done.output_tokens == 5
