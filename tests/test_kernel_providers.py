"""Tests for the kernel provider dispatch table."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from brain.kernel.providers import (
    ProviderUnknown,
    build_model_call_fn,
    list_known_providers,
    register_provider,
)
from brain.kernel.runner import ModelReply


@dataclass
class _FakeProviderResult:
    text: str = ""
    tool_calls: list[Any] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    partial: bool = False


class _FakeProvider:
    def __init__(self, *, model: str | None = None, **_: Any) -> None:
        self.model = model
        self.last_messages: list[dict[str, Any]] | None = None

    def generate(self, *, messages, tools, **kwargs):
        self.last_messages = messages
        return _FakeProviderResult(text=f"from {self.model or 'default'}")


# ---------------------------------------------------------------------------
# Catalogue + dispatch
# ---------------------------------------------------------------------------


def test_known_providers_includes_all_builtins():
    names = set(list_known_providers())
    assert {
        "anthropic",
        "openai",
        "openai-responses",
        "ollama",
        "gemini",
        "bedrock",
        "cohere",
    } <= names


def test_unknown_provider_raises_with_known_list():
    with pytest.raises(ProviderUnknown, match="unknown provider 'ghost'") as exc:
        build_model_call_fn("ghost")
    # The error message lists the registered providers for discoverability.
    assert "anthropic" in str(exc.value)


def test_empty_provider_name_rejected():
    with pytest.raises(ProviderUnknown):
        build_model_call_fn("")


def test_name_is_case_insensitive():
    """Same construction path for upper-case and mixed-case names."""

    def _fake(*, model=None, **_):
        return _FakeProvider(model=model)

    register_provider("uppercase_test", _fake)
    try:
        fn1 = build_model_call_fn("UPPERCASE_TEST")
        fn2 = build_model_call_fn("Uppercase_Test")
        assert callable(fn1)
        assert callable(fn2)
    finally:
        # Leave the global registry clean.
        from brain.kernel.providers import _PROVIDER_FACTORIES

        _PROVIDER_FACTORIES.pop("uppercase_test", None)


# ---------------------------------------------------------------------------
# register_provider
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_register_provider_then_build_and_invoke():
    captured: dict[str, Any] = {}

    def factory(*, model=None, **kwargs):
        captured["model"] = model
        captured["kwargs"] = kwargs
        return _FakeProvider(model=model)

    register_provider("my-custom", factory)
    try:
        from brain.kernel.agent_definition import AgentDefinition
        from brain.kernel.run_context import RunContext

        fn = build_model_call_fn("my-custom", model="custom-1")
        reply = await fn(RunContext(agent_name="t"), AgentDefinition(name="a"), [])
        assert isinstance(reply, ModelReply)
        assert reply.content == "from custom-1"
        assert captured["model"] == "custom-1"
    finally:
        from brain.kernel.providers import _PROVIDER_FACTORIES

        _PROVIDER_FACTORIES.pop("my-custom", None)


def test_register_provider_rejects_empty_name():
    with pytest.raises(ValueError, match="non-empty"):
        register_provider("   ", lambda **_: None)


def test_register_provider_overwrites_existing():
    register_provider("dup_test", lambda **_: _FakeProvider(model="v1"))
    register_provider("dup_test", lambda **_: _FakeProvider(model="v2"))
    try:
        fn = build_model_call_fn("dup_test")
        assert fn is not None  # construction succeeded with the latest factory
    finally:
        from brain.kernel.providers import _PROVIDER_FACTORIES

        _PROVIDER_FACTORIES.pop("dup_test", None)


# ---------------------------------------------------------------------------
# Provider kwargs threading
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_provider_kwargs_threaded_to_factory():
    seen: dict[str, Any] = {}

    def factory(*, model=None, **kwargs):
        seen.update(kwargs)
        return _FakeProvider(model=model)

    register_provider("kw_test", factory)
    try:
        from brain.kernel.agent_definition import AgentDefinition
        from brain.kernel.run_context import RunContext

        fn = build_model_call_fn("kw_test", model="m", provider_kwargs={"host": "localhost:99"})
        await fn(RunContext(agent_name="t"), AgentDefinition(name="a"), [])
        assert seen.get("host") == "localhost:99"
    finally:
        from brain.kernel.providers import _PROVIDER_FACTORIES

        _PROVIDER_FACTORIES.pop("kw_test", None)


# ---------------------------------------------------------------------------
# Streaming variant
# ---------------------------------------------------------------------------


@dataclass
class _FakeStreamEvent:
    type: str
    text: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    partial: bool = False


class _FakeStreamingProvider:
    def __init__(self, *, model=None, **_):
        self.model = model

    def generate(self, *, messages, tools, **kwargs):
        return _FakeProviderResult(text="non-stream")

    def generate_stream(self, *, messages, tools, **kwargs):
        yield _FakeStreamEvent(type="text_delta", text="hel")
        yield _FakeStreamEvent(type="text_delta", text="lo")
        yield _FakeStreamEvent(type="done", input_tokens=5, output_tokens=2)


@pytest.mark.asyncio
async def test_streaming_dispatch_forwards_deltas():
    register_provider("stream_test", lambda **_: _FakeStreamingProvider())
    try:
        from brain.kernel.agent_definition import AgentDefinition
        from brain.kernel.run_context import RunContext

        chunks: list[str] = []
        fn = build_model_call_fn("stream_test", streaming=True, on_delta=lambda s: chunks.append(s))
        reply = await fn(RunContext(agent_name="t"), AgentDefinition(name="a"), [])
        assert "".join(chunks) == "hello"
        assert reply.content == "hello"
    finally:
        from brain.kernel.providers import _PROVIDER_FACTORIES

        _PROVIDER_FACTORIES.pop("stream_test", None)


# ---------------------------------------------------------------------------
# Adapter kwargs (thinking budget, timeout, etc.)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_thinking_budget_threaded_through():
    captured: dict[str, Any] = {}

    class _CaptureProvider:
        def __init__(self, **_):
            pass

        def generate(self, *, messages, tools, **kwargs):
            captured.update(kwargs)
            return _FakeProviderResult(text="ok")

    register_provider("budget_test", lambda **_: _CaptureProvider())
    try:
        from brain.kernel.agent_definition import AgentDefinition
        from brain.kernel.run_context import RunContext

        fn = build_model_call_fn("budget_test", thinking_budget_tokens=4096)
        await fn(RunContext(agent_name="t"), AgentDefinition(name="a"), [])
        assert captured.get("thinking_budget_tokens") == 4096
    finally:
        from brain.kernel.providers import _PROVIDER_FACTORIES

        _PROVIDER_FACTORIES.pop("budget_test", None)
