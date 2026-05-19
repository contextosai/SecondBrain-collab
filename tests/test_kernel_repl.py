"""Tests for the generic agent REPL helper."""

from __future__ import annotations

import io
from collections.abc import AsyncIterator

import pytest

from brain.kernel.repl import render_event, run_demo_loop
from brain.kernel.session import InMemorySession
from brain.kernel.stream_events import (
    AgentSwitchedEvent,
    GuardrailTrippedEvent,
    HandoffEvent,
    RawDeltaEvent,
    RunCompletedEvent,
    StreamEvent,
    ToolEndedEvent,
    ToolStartedEvent,
)


# ---------------------------------------------------------------------------
# render_event
# ---------------------------------------------------------------------------


def test_render_text_delta_writes_payload():
    out = io.StringIO()
    render_event(RawDeltaEvent(data="hello"), out=out)
    assert out.getvalue() == "hello"


def test_render_thinking_delta_silent():
    out = io.StringIO()
    render_event(RawDeltaEvent(data="x", delta_type="thinking"), out=out)
    assert out.getvalue() == ""


def test_render_agent_switch_labels_agent():
    out = io.StringIO()
    render_event(AgentSwitchedEvent(new_agent="triage"), out=out)
    assert "[agent: triage]" in out.getvalue()


def test_render_handoff():
    out = io.StringIO()
    render_event(HandoffEvent(from_agent="a", to_agent="b"), out=out)
    assert "a -> b" in out.getvalue()


def test_render_tool_lifecycle():
    out = io.StringIO()
    render_event(ToolStartedEvent(agent_name="a", tool_name="search"), out=out)
    render_event(ToolEndedEvent(agent_name="a", tool_name="search", success=True), out=out)
    rendered = out.getvalue()
    assert "search starting" in rendered
    assert "search ok" in rendered


def test_render_tool_error_includes_error():
    out = io.StringIO()
    render_event(
        ToolEndedEvent(agent_name="a", tool_name="t", success=False, error="boom"),
        out=out,
    )
    assert "error: boom" in out.getvalue()


def test_render_guardrail_trip_includes_name_and_stage():
    out = io.StringIO()
    render_event(
        GuardrailTrippedEvent(agent_name="a", guardrail_name="deny", stage="input"),
        out=out,
    )
    assert "deny" in out.getvalue()
    assert "input" in out.getvalue()


def test_render_run_completed_with_error():
    out = io.StringIO()
    render_event(RunCompletedEvent(agent_name="a", error="boom"), out=out)
    assert "run failed: boom" in out.getvalue()


# ---------------------------------------------------------------------------
# run_demo_loop
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_demo_loop_exits_on_quit():
    session = InMemorySession("s")
    in_ = io.StringIO("quit\n")
    out = io.StringIO()

    async def runner(prompt: str, *, session) -> AsyncIterator[StreamEvent]:
        if False:  # pragma: no cover - generator typing
            yield  # noqa: B901
        return

    await run_demo_loop(runner, session=session, out=out, in_=in_)
    assert "> " in out.getvalue()


@pytest.mark.asyncio
async def test_demo_loop_runs_prompts_then_exits_on_eof():
    session = InMemorySession("s")
    in_ = io.StringIO("hello\nworld\n")  # EOF after both prompts
    out = io.StringIO()
    seen_prompts: list[str] = []

    async def runner(prompt: str, *, session) -> AsyncIterator[StreamEvent]:
        seen_prompts.append(prompt)
        yield RawDeltaEvent(data=f"echo:{prompt}")
        yield RunCompletedEvent(agent_name="echo", final_output=prompt)

    await run_demo_loop(runner, session=session, out=out, in_=in_)
    assert seen_prompts == ["hello", "world"]
    rendered = out.getvalue()
    assert "echo:hello" in rendered
    assert "echo:world" in rendered


@pytest.mark.asyncio
async def test_demo_loop_skips_blank_lines():
    session = InMemorySession("s")
    in_ = io.StringIO("\n\nhi\nexit\n")
    out = io.StringIO()
    seen: list[str] = []

    async def runner(prompt: str, *, session) -> AsyncIterator[StreamEvent]:
        seen.append(prompt)
        yield RawDeltaEvent(data="ok")

    await run_demo_loop(runner, session=session, out=out, in_=in_)
    assert seen == ["hi"]


@pytest.mark.asyncio
async def test_demo_loop_recovers_from_runner_error():
    session = InMemorySession("s")
    in_ = io.StringIO("first\nsecond\nexit\n")
    out = io.StringIO()
    seen: list[str] = []

    async def runner(prompt: str, *, session) -> AsyncIterator[StreamEvent]:
        seen.append(prompt)
        if prompt == "first":
            raise RuntimeError("oops")
        yield RawDeltaEvent(data="ok")

    await run_demo_loop(runner, session=session, out=out, in_=in_)
    assert seen == ["first", "second"]
    assert "[error: oops]" in out.getvalue()
