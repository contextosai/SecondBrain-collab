"""A tiny generic REPL for poking at an agent runtime.

This is a development utility, not a production interface — it reads
from stdin in a blocking loop, streams events from a runner callable,
and renders them to stdout in a way that's pleasant to read. Conversation
state is preserved across turns via a :class:`SessionProtocol` so the
agent sees full context every iteration.

The runner is supplied as a callable so this module stays decoupled
from any specific agent implementation::

    from brain.kernel.repl import run_demo_loop
    from brain.kernel.session import InMemorySession

    async def my_runner(prompt: str, *, session):
        async for event in my_agent.run_streamed(prompt, session=session):
            yield event

    asyncio.run(run_demo_loop(my_runner, session=InMemorySession("dev")))

Exit with ``exit``, ``quit``, an empty Ctrl-D, or Ctrl-C.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator, Callable
from typing import Any, Protocol

from brain.kernel.session import SessionProtocol
from brain.kernel.stream_events import (
    AgentSwitchedEvent,
    GuardrailTrippedEvent,
    HandoffEvent,
    RawDeltaEvent,
    RunCompletedEvent,
    RunItemEvent,
    StreamEvent,
    ToolEndedEvent,
    ToolStartedEvent,
)

__all__ = ["ReplRunner", "render_event", "run_demo_loop"]


class ReplRunner(Protocol):
    """A coroutine that yields :class:`StreamEvent` for a single user prompt."""

    def __call__(self, prompt: str, *, session: SessionProtocol) -> AsyncIterator[StreamEvent]: ...


def render_event(event: StreamEvent, *, out=sys.stdout) -> None:
    """Format a single event for human-friendly stdout rendering."""
    if isinstance(event, RawDeltaEvent):
        if event.delta_type == "text" and event.data is not None:
            out.write(str(event.data))
            out.flush()
        return
    if isinstance(event, AgentSwitchedEvent):
        out.write(f"\n[agent: {event.new_agent}]\n")
        out.flush()
        return
    if isinstance(event, HandoffEvent):
        out.write(f"\n[handoff: {event.from_agent} -> {event.to_agent}]\n")
        out.flush()
        return
    if isinstance(event, ToolStartedEvent):
        out.write(f"\n[tool: {event.tool_name} starting]\n")
        out.flush()
        return
    if isinstance(event, ToolEndedEvent):
        marker = "ok" if event.success else f"error: {event.error}"
        out.write(f"[tool: {event.tool_name} {marker}]\n")
        out.flush()
        return
    if isinstance(event, GuardrailTrippedEvent):
        out.write(f"\n[guardrail tripped: {event.guardrail_name} ({event.stage})]\n")
        out.flush()
        return
    if isinstance(event, RunCompletedEvent):
        if event.error:
            out.write(f"\n[run failed: {event.error}]\n")
        else:
            out.write("\n")
        out.flush()
        return
    if isinstance(event, RunItemEvent):
        # Default rendering — silent unless caller swaps the renderer.
        return


async def run_demo_loop(
    runner: ReplRunner,
    *,
    session: SessionProtocol,
    prompt_prefix: str = "> ",
    renderer: Callable[[StreamEvent], Any] | None = None,
    out=sys.stdout,
    in_=sys.stdin,
) -> None:
    """Block in a REPL until the user exits.

    ``runner`` is invoked once per user turn; the iterator it returns is
    fully consumed before reading the next prompt. The active
    :class:`SessionProtocol` is threaded through unchanged so the
    runner can call ``session.add_items`` itself. When ``renderer`` is
    omitted, :func:`render_event` is used with the same ``out`` stream
    so test harnesses can capture output cleanly.
    """

    if renderer is None:

        def renderer(event: StreamEvent) -> None:
            render_event(event, out=out)

    while True:
        try:
            out.write(prompt_prefix)
            out.flush()
            line = await asyncio.to_thread(in_.readline)
        except (
            KeyboardInterrupt,
            EOFError,
        ):  # silent-ok: fail-soft, surface via metric/log elsewhere
            out.write("\n")
            return

        if line == "":  # EOF
            out.write("\n")
            return
        prompt = line.strip()
        if not prompt:
            continue
        if prompt.lower() in {"exit", "quit"}:
            return

        try:
            async for event in runner(prompt, session=session):
                renderer(event)
        except KeyboardInterrupt:  # silent-ok: fail-soft, surface via metric/log elsewhere
            out.write("\n[interrupted]\n")
            out.flush()
            continue
        except Exception as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
            out.write(f"\n[error: {exc}]\n")
            out.flush()
            continue
