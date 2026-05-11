"""Provider runtime tests for Gemini and Anthropic adapters."""

from __future__ import annotations

import json

import pytest

from brain.providers import make_provider
from brain.providers.anthropic_messages import AnthropicMessagesProvider
from brain.providers.base import ToolCall
from brain.providers.gemini_rest import GeminiProvider

pytestmark = [pytest.mark.integration]


class _FakeHTTPResponse:
    def __init__(self, payload: dict):
        self._data = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        _ = (exc_type, exc, tb)
        return False


def test_make_provider_supports_all_chat_backends(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "g-test")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a-test")

    gemini = make_provider("gemini", "gemini-2.0-flash")
    anthropic = make_provider("anthropic", "claude-3-7-sonnet-latest")

    assert isinstance(gemini, GeminiProvider)
    assert isinstance(anthropic, AnthropicMessagesProvider)


def test_gemini_provider_parses_text_and_tool_calls(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "g-test")

    payload = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {"text": "Need local facts."},
                        {
                            "functionCall": {
                                "name": "local_search",
                                "args": {"query": "sqlite", "top_k": 3},
                            }
                        },
                    ]
                }
            }
        ]
    }
    monkeypatch.setattr(
        "brain.providers.gemini_rest.urllib.request.urlopen",
        lambda *args, **kwargs: _FakeHTTPResponse(payload),
    )

    provider = GeminiProvider(model="gemini-2.0-flash")
    result = provider.generate(
        messages=[{"role": "user", "content": "Find sqlite notes"}],
        tools=[
            {
                "type": "function",
                "name": "local_search",
                "description": "search",
                "parameters": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                },
            }
        ],
    )

    assert "Need local facts" in result.text
    assert len(result.tool_calls) == 1
    call = result.tool_calls[0]
    assert isinstance(call, ToolCall)
    assert call.name == "local_search"
    assert call.arguments["query"] == "sqlite"


def test_anthropic_provider_parses_text_and_tool_calls(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a-test")

    payload = {
        "id": "msg_123",
        "type": "message",
        "content": [
            {"type": "text", "text": "I should inspect local notes."},
            {
                "type": "tool_use",
                "id": "toolu_123",
                "name": "open_loops",
                "input": {},
            },
        ],
    }
    monkeypatch.setattr(
        "brain.providers.anthropic_messages.urllib.request.urlopen",
        lambda *args, **kwargs: _FakeHTTPResponse(payload),
    )

    provider = AnthropicMessagesProvider(model="claude-3-7-sonnet-latest")
    result = provider.generate(
        messages=[{"role": "user", "content": "Any open loops?"}],
        tools=[
            {
                "type": "function",
                "name": "open_loops",
                "description": "open loops",
                "parameters": {"type": "object", "properties": {}},
            }
        ],
    )

    assert "inspect local notes" in result.text
    assert len(result.tool_calls) == 1
    call = result.tool_calls[0]
    assert call.id == "toolu_123"
    assert call.name == "open_loops"
