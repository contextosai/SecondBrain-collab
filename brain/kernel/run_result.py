"""Result objects returned by the kernel runner.

Two shapes:

* :class:`RunResult` — the final outcome of a non-streamed run.
  Holds the typed ``final_output``, the full transcript of
  :class:`RunItem` instances, accumulated :class:`Usage`,
  per-tool stats, guardrail results, and the name of the last
  agent that produced output. Convenience helpers expose the
  flattened message list and any guardrail trip information.
* :class:`StreamedRunResult` — an async iterator wrapper for
  streamed runs. Subscribers iterate via :meth:`stream_events`;
  when the stream finishes the final :class:`RunResult` is
  available via :meth:`finalize`.

The runner constructs these; callers consume them. They deliberately
contain no execution logic.

Example::

    result = await Runner.run(agent_def, "Hi", session=session)
    print(result.final_output)
    print(f"used {result.usage.total_tokens} tokens")
    for item in result.items:
        ...

    streamed = Runner.run_streamed(agent_def, "Hi")
    async for event in streamed.stream_events():
        ...
    final = streamed.final_result   # RunResult, set on stream completion
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from brain.kernel.guardrails import InputGuardrailRunResult, OutputGuardrailRunResult
from brain.kernel.items import RunItem
from brain.kernel.stream_events import StreamEvent
from brain.kernel.tool_use_tracker import ToolUseTracker
from brain.kernel.usage import Usage

__all__ = ["RunResult", "StreamedRunResult"]


@dataclass
class RunResult:
    """Terminal outcome of an agent run."""

    final_output: Any = None
    items: list[RunItem] = field(default_factory=list)
    last_agent: str = ""
    usage: Usage = field(default_factory=Usage)
    tool_use: ToolUseTracker = field(default_factory=ToolUseTracker)
    input_guardrail_results: list[InputGuardrailRunResult] = field(default_factory=list)
    output_guardrail_results: list[OutputGuardrailRunResult] = field(default_factory=list)
    turn_count: int = 0
    error: str | None = None
    # Set when the Runner is configured with an ExecutionLog. Lets the
    # caller correlate this RunResult with rows in the execution log
    # (e.g. for postmortems or to resume after a crash).
    exec_id: str = ""

    @property
    def ok(self) -> bool:
        return self.error is None and self.final_output is not None

    @property
    def tripped_guardrails(self) -> list[str]:
        """Names of any guardrails (input or output) whose tripwire fired."""
        names = [
            r.guardrail.display_name()
            for r in self.input_guardrail_results
            if r.result.tripwire_triggered
        ]
        names += [
            r.guardrail.display_name()
            for r in self.output_guardrail_results
            if r.result.tripwire_triggered
        ]
        return names

    def to_input_list(self) -> list[dict[str, Any]]:
        """Flatten the transcript to provider-style ``{role, content}`` messages.

        Wraps :func:`brain.kernel.items.to_messages` so callers can
        round-trip a finished run back into a next turn's input.
        """
        from brain.kernel.items import to_messages

        return to_messages(self.items)


class StreamedRunResult:
    """Async-iterator wrapper over a streamed run.

    Holds an internal queue the runner pushes :class:`StreamEvent`
    instances onto; consumers iterate via :meth:`stream_events`. Once
    the runner signals completion, :attr:`final_result` is set and
    :meth:`finalize` returns it (awaiting completion if needed).
    """

    def __init__(self) -> None:
        self._queue: asyncio.Queue[StreamEvent | object] = asyncio.Queue()
        self._sentinel: object = object()
        self._final: RunResult | None = None
        self._done: asyncio.Event = asyncio.Event()
        self._error: BaseException | None = None

    # --- Producer-side (used by the runner) -----------------------------

    def push(self, event: StreamEvent) -> None:
        self._queue.put_nowait(event)

    def complete(self, result: RunResult) -> None:
        self._final = result
        self._queue.put_nowait(self._sentinel)
        self._done.set()

    def fail(self, exc: BaseException) -> None:
        self._error = exc
        self._queue.put_nowait(self._sentinel)
        self._done.set()

    # --- Consumer-side --------------------------------------------------

    async def stream_events(self) -> AsyncIterator[StreamEvent]:
        """Yield events until the runner marks the stream complete."""
        while True:
            item = await self._queue.get()
            if item is self._sentinel:
                if self._error is not None:
                    raise self._error
                return
            yield item  # type: ignore[misc]

    @property
    def final_result(self) -> RunResult | None:
        return self._final

    async def finalize(self) -> RunResult:
        """Wait for the runner to signal completion and return the result."""
        await self._done.wait()
        if self._error is not None:
            raise self._error
        assert self._final is not None
        return self._final
