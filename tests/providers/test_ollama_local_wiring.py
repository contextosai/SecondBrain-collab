"""Local-model wiring regression tests for the Ollama provider.

Covers the two defects that made a working local Ollama install unusable from
the CLI:

* Thinking models stream a long reasoning block before their answer. Measured on
  ``qwen3.5:4b``, one structured JSON classification took 54.7s with thinking
  and 2.3s without, for the same answer. The runtime issues several such calls
  per turn, so ``sb chat --print`` produced no output for minutes and looked
  hung. Thinking is now opt-in.
* ``timeout_s`` is httpx's *per-read* timeout, so it only fires when the daemon
  goes quiet. A model that keeps emitting tokens streams past it forever, which
  is why slow generation was indistinguishable from a hang. A total wall-clock
  budget now turns that into a visible error.

No network: a fake client stands in for ``ollama.Client``.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from brain.providers.ollama import OllamaCallTimeout, OllamaProvider


def _chunk(content: str = "", *, done: bool = False) -> Any:
    return SimpleNamespace(
        message=SimpleNamespace(content=content, tool_calls=None, thinking=None),
        done=done,
        prompt_eval_count=1,
        eval_count=1,
    )


class _FakeClient:
    """Records the kwargs it was called with and replays fixed chunks."""

    def __init__(self, chunks: list[Any] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._chunks = chunks if chunks is not None else [_chunk("PONG", done=True)]

    def chat(self, **kwargs: Any):
        self.calls.append(kwargs)
        return iter(self._chunks)


class _LegacyClient(_FakeClient):
    """An older ollama client that predates the ``think`` parameter."""

    def chat(self, **kwargs: Any):
        if "think" in kwargs:
            raise TypeError("chat() got an unexpected keyword argument 'think'")
        return super().chat(**kwargs)


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("SB_OLLAMA_THINK", "SB_OLLAMA_MAX_SECONDS", "SB_OLLAMA_TIMEOUT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SB_OLLAMA_MODEL", "qwen3.5:4b")


def _provider_with(monkeypatch: pytest.MonkeyPatch, client: _FakeClient) -> OllamaProvider:
    provider = OllamaProvider()
    monkeypatch.setattr(provider, "_get_client", lambda *a, **k: client)
    return provider


def test_thinking_is_disabled_by_default(clean_env, monkeypatch):
    """Without opt-in, the provider must suppress the reasoning stream."""
    client = _FakeClient()
    provider = _provider_with(monkeypatch, client)

    result = provider.generate([{"role": "user", "content": "ping"}], [])

    assert result.text == "PONG"
    assert client.calls, "the client was never called"
    assert client.calls[0].get("think") is False, (
        "think must default to False: a thinking model otherwise spends tens of "
        "seconds per internal call before any output reaches the user"
    )


def test_thinking_can_be_opted_into(clean_env, monkeypatch):
    """SB_OLLAMA_THINK=1 restores the reasoning stream for users who want it."""
    monkeypatch.setenv("SB_OLLAMA_THINK", "1")
    client = _FakeClient()
    provider = _provider_with(monkeypatch, client)

    provider.generate([{"role": "user", "content": "ping"}], [])

    assert "think" not in client.calls[0], (
        "with thinking opted in the provider should not pass think at all, "
        "leaving the model's own default in place"
    )


def test_streaming_path_also_suppresses_thinking(clean_env, monkeypatch):
    """generate_stream shares the same budget and think handling as generate."""
    client = _FakeClient()
    provider = _provider_with(monkeypatch, client)

    events = list(provider.generate_stream([{"role": "user", "content": "ping"}], []))

    assert client.calls[0].get("think") is False
    assert any(getattr(event, "type", "") == "text_delta" for event in events)


def test_falls_back_when_client_predates_think(clean_env, monkeypatch):
    """An older ollama client must not break: retry without the parameter."""
    client = _LegacyClient()
    provider = _provider_with(monkeypatch, client)

    result = provider.generate([{"role": "user", "content": "ping"}], [])

    assert result.text == "PONG"
    assert "think" not in client.calls[0]


def test_total_budget_stops_an_endless_stream(clean_env, monkeypatch):
    """A model that keeps emitting must fail visibly, not stream forever.

    The per-read timeout cannot catch this: every chunk arrives promptly, so
    httpx is satisfied while the call never ends.
    """
    monkeypatch.setenv("SB_OLLAMA_MAX_SECONDS", "1")

    def _endless():
        while True:
            yield _chunk("tokens ")

    class _EndlessClient(_FakeClient):
        def chat(self, **kwargs: Any):
            self.calls.append(kwargs)
            return _endless()

    provider = _provider_with(monkeypatch, _EndlessClient())

    ticks = iter([0.0] + [10.0] * 50)
    monkeypatch.setattr("brain.providers.ollama.time.monotonic", lambda: next(ticks, 10.0))

    with pytest.raises(OllamaCallTimeout) as excinfo:
        provider.generate([{"role": "user", "content": "ping"}], [])

    message = str(excinfo.value)
    assert "qwen3.5:4b" in message, "the error should name the model"
    assert "SB_OLLAMA_MAX_SECONDS" in message, "the error should name the knob to raise"


def test_budget_of_zero_means_unbounded(clean_env, monkeypatch):
    """Operators can opt out of the budget entirely."""
    monkeypatch.setenv("SB_OLLAMA_MAX_SECONDS", "0")
    client = _FakeClient()
    provider = _provider_with(monkeypatch, client)

    ticks = iter([0.0, 10_000.0])
    monkeypatch.setattr("brain.providers.ollama.time.monotonic", lambda: next(ticks, 10_000.0))

    result = provider.generate([{"role": "user", "content": "ping"}], [])
    assert result.text == "PONG"
