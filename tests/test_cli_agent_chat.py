"""Tests for the ``sb agent chat`` REPL.

The chat command's interactive loop is exposed as :func:`_chat_loop`
so tests can drive it with a scripted async stdin reader without
spawning a subprocess. Streaming is exercised end-to-end against a
:class:`_FakeProvider` (no network).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from brain.cli.agent_cmd import _chat_loop, _load_definition
from brain.kernel.runner import Runner
from brain.kernel.session import InMemorySession


# ---------------------------------------------------------------------------
# Helpers — scripted stdin + fake provider
# ---------------------------------------------------------------------------


def _scripted_input(lines: list[str | None]) -> Callable[[str], Awaitable[str | None]]:
    """Build an async stdin reader that yields *lines* in order.

    Each entry is a single user line; ``None`` simulates EOF (Ctrl-D)
    which makes the chat loop return.
    """

    seq = list(lines)

    async def _read(prefix: str) -> str | None:  # signature mirrors _stdin_reader
        if not seq:
            return None
        return seq.pop(0)

    return _read


@dataclass
class _FakeProviderResult:
    text: str = ""
    tool_calls: list[Any] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    partial: bool = False


@dataclass
class _FakeStreamEvent:
    type: str
    text: str = ""
    tool_call: Any = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    partial: bool = False


class _ScriptedFakeProvider:
    """Replays a queue of replies; records the inbound messages per turn."""

    def __init__(self, replies: list[str]) -> None:
        self.replies = list(replies)
        self.calls: list[list[dict[str, Any]]] = []

    def _next_text(self) -> str:
        if not self.replies:
            return ""
        return self.replies.pop(0)

    def generate(self, *, messages, tools, **kwargs):
        self.calls.append(list(messages))
        return _FakeProviderResult(text=self._next_text(), input_tokens=5, output_tokens=3)

    def generate_stream(self, *, messages, tools, **kwargs):
        self.calls.append(list(messages))
        text = self._next_text()
        if text:
            mid = max(1, len(text) // 2)
            yield _FakeStreamEvent(type="text_delta", text=text[:mid])
            yield _FakeStreamEvent(type="text_delta", text=text[mid:])
        yield _FakeStreamEvent(type="done", input_tokens=5, output_tokens=3)


def _agent_yaml(tmp_path: Path, *, name: str = "echo") -> Path:
    f = tmp_path / f"{name}.yaml"
    f.write_text(f"name: {name}\ninstructions: be brief\n")
    return f


def _build_fake_dispatch(provider: _ScriptedFakeProvider):
    """Return a build_model_call_fn-compatible factory that always returns *provider*."""

    def _factory(name, *, model=None, streaming=False, on_delta=None, **kwargs):
        from brain.kernel.anthropic_adapter import (
            make_model_call_fn,
            make_streaming_model_call_fn,
        )

        if streaming:
            return make_streaming_model_call_fn(provider, on_delta=on_delta)
        return make_model_call_fn(provider)

    return _factory


async def _run_chat(
    tmp_path: Path,
    *,
    lines: list[str | None],
    replies: list[str],
    stream: bool = False,
) -> tuple[_ScriptedFakeProvider, InMemorySession]:
    """Drive _chat_loop hermetically and return (provider, session)."""
    yaml_file = _agent_yaml(tmp_path)
    agent, _registry, _executor, boot, graph = _load_definition(yaml_file, with_stack=False)
    provider = _ScriptedFakeProvider(replies)
    session = InMemorySession("test-chat")
    await _chat_loop(
        agent=agent,
        graph=graph,
        provider="anthropic",  # dispatch is faked so name is irrelevant
        stream=stream,
        session=session,
        max_turns=3,
        boot=boot,
        build_model_call_fn=_build_fake_dispatch(provider),
        runner_cls=Runner,
        in_=_scripted_input(lines),
    )
    return provider, session


# ---------------------------------------------------------------------------
# Single-turn happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_single_turn_records_user_and_assistant_in_session(tmp_path):
    provider, session = await _run_chat(tmp_path, lines=["hello", "/exit"], replies=["hi there"])
    items = await session.get_items()
    roles = [it["role"] for it in items]
    assert roles == ["user", "assistant"]
    assert items[0]["content"] == "hello"
    assert items[1]["content"] == "hi there"
    assert len(provider.calls) == 1


@pytest.mark.asyncio
async def test_eof_terminates_loop_cleanly(tmp_path):
    # First turn runs, then EOF (None) stops the loop.
    provider, session = await _run_chat(tmp_path, lines=["hello", None], replies=["hi"])
    assert len(provider.calls) == 1
    items = await session.get_items()
    assert items[-1]["content"] == "hi"


# ---------------------------------------------------------------------------
# Multi-turn conversation persists history
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_multi_turn_history_grows(tmp_path):
    provider, session = await _run_chat(
        tmp_path,
        lines=["first", "second", "third", "/quit"],
        replies=["r1", "r2", "r3"],
    )
    items = await session.get_items()
    contents = [it["content"] for it in items]
    assert contents == ["first", "r1", "second", "r2", "third", "r3"]
    assert len(provider.calls) == 3


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_quit_command_exits_without_running(tmp_path):
    provider, session = await _run_chat(tmp_path, lines=["/quit"], replies=["never-said"])
    assert provider.calls == []
    assert await session.get_items() == []


@pytest.mark.asyncio
async def test_exit_command_exits_after_first_turn(tmp_path):
    provider, session = await _run_chat(
        tmp_path,
        lines=["hi", "/exit"],
        replies=["bye"],
    )
    assert len(provider.calls) == 1


@pytest.mark.asyncio
async def test_reset_command_clears_session(tmp_path):
    provider, session = await _run_chat(
        tmp_path,
        lines=["first", "/reset", "second", "/exit"],
        replies=["r1", "r2"],
    )
    items = await session.get_items()
    # After /reset only the second turn's user+assistant should remain.
    contents = [it["content"] for it in items]
    assert contents == ["second", "r2"]
    assert len(provider.calls) == 2


@pytest.mark.asyncio
async def test_blank_lines_skipped(tmp_path):
    provider, session = await _run_chat(
        tmp_path,
        lines=["", "   ", "real", "/exit"],
        replies=["only-real"],
    )
    assert len(provider.calls) == 1


# ---------------------------------------------------------------------------
# Streaming variant
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_streaming_invokes_generate_stream(tmp_path):
    provider, _session = await _run_chat(
        tmp_path,
        lines=["go", "/exit"],
        replies=["chunked answer"],
        stream=True,
    )
    # generate_stream was called (recorded the messages).
    assert len(provider.calls) == 1


# ---------------------------------------------------------------------------
# Robustness: runner exceptions don't break the loop
# ---------------------------------------------------------------------------


class _ExplodingProvider(_ScriptedFakeProvider):
    def generate(self, *, messages, tools, **kwargs):
        self.calls.append(list(messages))
        if len(self.calls) == 1:
            raise RuntimeError("server down")
        return _FakeProviderResult(text="recovered", input_tokens=1, output_tokens=1)


@pytest.mark.asyncio
async def test_runner_exception_does_not_terminate_loop(tmp_path):
    yaml_file = _agent_yaml(tmp_path)
    agent, _r, _e, boot, graph = _load_definition(yaml_file, with_stack=False)
    provider = _ExplodingProvider([])
    session = InMemorySession("recoverable")
    await _chat_loop(
        agent=agent,
        graph=graph,
        provider="anthropic",
        stream=False,
        session=session,
        max_turns=2,
        boot=boot,
        build_model_call_fn=_build_fake_dispatch(provider),
        runner_cls=Runner,
        in_=_scripted_input(["first try", "second try", "/exit"]),
    )
    items = await session.get_items()
    # First turn errored — only the user line landed in the session.
    # Second turn succeeded — recovery message recorded.
    contents = [it["content"] for it in items]
    assert "first try" in contents
    assert "second try" in contents
    assert "recovered" in contents
