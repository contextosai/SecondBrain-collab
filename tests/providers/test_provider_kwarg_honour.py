"""Tests that real providers honour per-call kwargs from agent.model_settings.

Covers the residual gap documented in the slice-16 memory: the kernel's
`make_model_call_fn` threads `agent.model_settings` as `**kwargs` into
`provider.generate()` and `provider.generate_stream()`, but until slice 17
the AnthropicMessagesProvider built its payload from `self.max_tokens`
only and the OpenAI compatible provider discarded kwargs.

Approach: monkey-patch the providers' HTTP request methods to capture
the payload that *would* have been sent. Hermetic — no network, no API
key required.
"""

from __future__ import annotations

import io
import json
from contextlib import contextmanager
from typing import Any

import pytest

from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.anthropic_adapter import make_model_call_fn
from brain.kernel.model_settings import ModelSettings
from brain.kernel.runner import Runner


# ---------------------------------------------------------------------------
# Anthropic
# ---------------------------------------------------------------------------


def _install_anthropic_capture(monkeypatch, response_body: dict[str, Any]) -> dict[str, Any]:
    """Stub `urllib.request.urlopen` for the Anthropic provider.

    Returns a dict the test can read after `generate` to inspect the
    captured request payload.
    """
    captured: dict[str, Any] = {}

    class _FakeResp:
        status = 200
        headers: dict[str, str] = {}

        def __init__(self, body: bytes) -> None:
            self._body = body

        def read(self) -> bytes:
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def _fake_urlopen(req, timeout=None):
        captured["url"] = req.full_url
        captured["headers"] = dict(req.headers)
        captured["payload"] = json.loads(req.data.decode("utf-8"))
        return _FakeResp(json.dumps(response_body).encode("utf-8"))

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    return captured


@pytest.fixture
def anthropic_provider(monkeypatch):
    from brain.providers.anthropic_messages import AnthropicMessagesProvider

    # Set an API key so the provider's check passes.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("SB_ANTHROPIC_MODEL", "claude-test")
    monkeypatch.setenv("SB_ANTHROPIC_MAX_TOKENS", "1024")
    return AnthropicMessagesProvider()


def _anthropic_response() -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": "ok"}],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 5, "output_tokens": 1},
    }


@pytest.mark.asyncio
async def test_anthropic_kwargs_max_tokens_overrides_env(monkeypatch, anthropic_provider):
    captured = _install_anthropic_capture(monkeypatch, _anthropic_response())
    fn = make_model_call_fn(anthropic_provider)
    agent = AgentDefinition(
        name="x", model_settings=ModelSettings(max_tokens=256, temperature=0.4, top_p=0.9)
    )
    result = await Runner.run(agent, "hi", model_call_fn=fn)
    assert result.final_output == "ok"
    assert captured["payload"]["max_tokens"] == 256
    assert captured["payload"]["temperature"] == 0.4
    assert captured["payload"]["top_p"] == 0.9


@pytest.mark.asyncio
async def test_anthropic_default_max_tokens_used_when_kwargs_empty(monkeypatch, anthropic_provider):
    captured = _install_anthropic_capture(monkeypatch, _anthropic_response())
    fn = make_model_call_fn(anthropic_provider)
    agent = AgentDefinition(name="x")  # empty settings
    await Runner.run(agent, "hi", model_call_fn=fn)
    # Env-provided default still wins when caller passes nothing.
    assert captured["payload"]["max_tokens"] == 1024
    # Temperature not set when not requested.
    assert "temperature" not in captured["payload"]


@pytest.mark.asyncio
async def test_anthropic_stop_sequences_flow_through(monkeypatch, anthropic_provider):
    captured = _install_anthropic_capture(monkeypatch, _anthropic_response())
    fn = make_model_call_fn(anthropic_provider)
    agent = AgentDefinition(name="x", model_settings=ModelSettings(stop=["END", "STOP"]))
    await Runner.run(agent, "hi", model_call_fn=fn)
    assert captured["payload"]["stop_sequences"] == ["END", "STOP"]


@pytest.mark.asyncio
async def test_anthropic_top_k_flows_through(monkeypatch, anthropic_provider):
    captured = _install_anthropic_capture(monkeypatch, _anthropic_response())
    fn = make_model_call_fn(anthropic_provider)
    agent = AgentDefinition(name="x", model_settings=ModelSettings(top_k=40))
    await Runner.run(agent, "hi", model_call_fn=fn)
    assert captured["payload"]["top_k"] == 40


def test_anthropic_generate_with_no_kwargs_is_backwards_compatible(monkeypatch, anthropic_provider):
    """Direct provider use with no kwargs is unchanged after the patch."""
    captured = _install_anthropic_capture(monkeypatch, _anthropic_response())
    result = anthropic_provider.generate(messages=[{"role": "user", "content": "hi"}], tools=[])
    assert result.text == "ok"
    # No temperature/top_p/stop_sequences land in payload when nothing supplied.
    payload = captured["payload"]
    assert "temperature" not in payload
    assert "top_p" not in payload
    assert "stop_sequences" not in payload


# ---------------------------------------------------------------------------
# OpenAI-compatible
# ---------------------------------------------------------------------------


@contextmanager
def _capture_openai_request(monkeypatch, response_body: dict[str, Any]):
    """Patch OpenAICompatibleProvider._request to capture the payload."""
    captured: dict[str, Any] = {}

    class _FakeResp:
        status = 200

        def __init__(self, body: bytes) -> None:
            self._body = io.BytesIO(body)

        def read(self, *a, **kw):
            return self._body.read(*a, **kw)

        def __iter__(self):
            return iter(self._body)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    @contextmanager
    def _fake_request(self, payload, *, timeout_s, stream):
        captured["payload"] = payload
        captured["stream"] = stream
        yield _FakeResp(json.dumps(response_body).encode("utf-8"))

    from brain.providers.openai_compatible import OpenAICompatibleProvider

    monkeypatch.setattr(OpenAICompatibleProvider, "_request", _fake_request)
    yield captured


@pytest.fixture
def openai_provider(monkeypatch):
    from brain.providers.openai_compatible import OpenAICompatibleProvider
    from brain.providers.provider_registry import get_provider_spec

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    spec = get_provider_spec("openai")
    return OpenAICompatibleProvider(spec=spec, model="gpt-test")


def _openai_response() -> dict[str, Any]:
    return {
        "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6},
    }


@pytest.mark.asyncio
async def test_openai_kwargs_threaded_into_payload(monkeypatch, openai_provider):
    with _capture_openai_request(monkeypatch, _openai_response()) as captured:
        fn = make_model_call_fn(openai_provider)
        agent = AgentDefinition(
            name="x",
            model_settings=ModelSettings(
                temperature=0.2,
                top_p=0.95,
                max_tokens=300,
                presence_penalty=0.1,
                frequency_penalty=0.2,
                seed=42,
            ),
        )
        await Runner.run(agent, "hi", model_call_fn=fn)
    p = captured["payload"]
    assert p["temperature"] == 0.2
    assert p["top_p"] == 0.95
    assert p["max_tokens"] == 300
    assert p["presence_penalty"] == 0.1
    assert p["frequency_penalty"] == 0.2
    assert p["seed"] == 42


@pytest.mark.asyncio
async def test_openai_default_no_extras_when_settings_empty(monkeypatch, openai_provider):
    with _capture_openai_request(monkeypatch, _openai_response()) as captured:
        fn = make_model_call_fn(openai_provider)
        await Runner.run(AgentDefinition(name="x"), "hi", model_call_fn=fn)
    p = captured["payload"]
    for k in (
        "temperature",
        "top_p",
        "max_tokens",
        "presence_penalty",
        "frequency_penalty",
        "seed",
        "stop",
    ):
        assert k not in p


def test_openai_generate_with_no_kwargs_is_backwards_compatible(monkeypatch, openai_provider):
    with _capture_openai_request(monkeypatch, _openai_response()) as captured:
        result = openai_provider.generate(messages=[{"role": "user", "content": "hi"}], tools=[])
    assert result.text == "ok"
    p = captured["payload"]
    assert "temperature" not in p
    assert "max_tokens" not in p


def test_openai_explicit_generate_kwargs_flow_through(monkeypatch, openai_provider):
    with _capture_openai_request(monkeypatch, _openai_response()) as captured:
        openai_provider.generate(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            temperature=0.7,
            max_tokens=128,
        )
    assert captured["payload"]["temperature"] == 0.7
    assert captured["payload"]["max_tokens"] == 128
