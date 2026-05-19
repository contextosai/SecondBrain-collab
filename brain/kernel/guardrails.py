"""Run-level input/output guardrails for agent execution.

A guardrail is a small, optional check that runs alongside (or after) the
main agent loop and can *halt* execution by raising a "tripwire". Two
flavours exist:

* :class:`InputGuardrail` — receives the raw input before the agent runs.
  Can run in parallel with the first LLM call (``run_in_parallel=True``,
  the default) or strictly before it (``run_in_parallel=False``).
* :class:`OutputGuardrail` — receives the agent's final output and decides
  whether to accept it.

Guardrails return a :class:`GuardrailResult` with a ``tripwire_triggered``
flag and arbitrary ``output_info`` for telemetry. When the tripwire fires,
the runtime raises :class:`InputGuardrailTripwire` or
:class:`OutputGuardrailTripwire`, which carry the original result for
inspection.

Two decorator forms are supported — bare ``@input_guardrail`` and
``@input_guardrail(name=..., run_in_parallel=False)``. The same applies to
``@output_guardrail``. Sync and async functions are both accepted; the
runtime awaits whatever the function returns.

Typical wiring::

    from brain.kernel.guardrails import (
        GuardrailResult,
        InputGuardrailTripwire,
        input_guardrail,
        run_input_guardrails,
    )

    @input_guardrail
    def deny_secrets(ctx, agent_name, payload) -> GuardrailResult:
        text = payload if isinstance(payload, str) else str(payload)
        return GuardrailResult(
            tripwire_triggered="api_key" in text.lower(),
            output_info={"scanned_chars": len(text)},
        )

    try:
        results = await run_input_guardrails([deny_secrets], ctx, "agent", "hello")
    except InputGuardrailTripwire as exc:
        log("blocked", exc.result.output_info)
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar, overload

from brain.kernel.run_context import RunContext

__all__ = [
    "GuardrailResult",
    "InputGuardrail",
    "InputGuardrailRunResult",
    "InputGuardrailTripwire",
    "OutputGuardrail",
    "OutputGuardrailRunResult",
    "OutputGuardrailTripwire",
    "input_guardrail",
    "output_guardrail",
    "run_input_guardrails",
    "run_output_guardrails",
]


T = TypeVar("T")


@dataclass
class GuardrailResult:
    """Return value of a guardrail function.

    ``output_info`` is an arbitrary payload (dict, dataclass, str, …) that
    the runtime persists for debugging and metrics. It is never sent to the
    LLM directly.
    """

    tripwire_triggered: bool
    output_info: Any = None


# ---------------------------------------------------------------------------
# Input guardrails
# ---------------------------------------------------------------------------


InputGuardrailFn = Callable[[RunContext, str, Any], "GuardrailResult | Awaitable[GuardrailResult]"]


@dataclass
class InputGuardrail:
    """A check that runs before (or in parallel with) the agent loop."""

    fn: InputGuardrailFn
    name: str | None = None
    run_in_parallel: bool = True

    def display_name(self) -> str:
        if self.name:
            return self.name
        return getattr(self.fn, "__name__", "input_guardrail")

    async def run(
        self, ctx: RunContext, agent_name: str, payload: Any
    ) -> "InputGuardrailRunResult":
        if not callable(self.fn):
            raise TypeError(f"Guardrail function must be callable, got {self.fn!r}")
        out = self.fn(ctx, agent_name, payload)
        if inspect.isawaitable(out):
            out = await out
        if not isinstance(out, GuardrailResult):
            raise TypeError(
                f"Guardrail {self.display_name()!r} returned {type(out).__name__}, "
                "expected GuardrailResult"
            )
        return InputGuardrailRunResult(guardrail=self, result=out)


@dataclass
class InputGuardrailRunResult:
    guardrail: InputGuardrail
    result: GuardrailResult


class InputGuardrailTripwire(RuntimeError):
    """Raised when an input guardrail's tripwire fires."""

    def __init__(self, run_result: InputGuardrailRunResult) -> None:
        self.run_result = run_result
        super().__init__(f"Input guardrail {run_result.guardrail.display_name()!r} tripped")

    @property
    def result(self) -> GuardrailResult:
        return self.run_result.result


# ---------------------------------------------------------------------------
# Output guardrails
# ---------------------------------------------------------------------------


OutputGuardrailFn = Callable[[RunContext, str, Any], "GuardrailResult | Awaitable[GuardrailResult]"]


@dataclass
class OutputGuardrail:
    """A check that runs against the agent's final output."""

    fn: OutputGuardrailFn
    name: str | None = None

    def display_name(self) -> str:
        if self.name:
            return self.name
        return getattr(self.fn, "__name__", "output_guardrail")

    async def run(
        self, ctx: RunContext, agent_name: str, agent_output: Any
    ) -> "OutputGuardrailRunResult":
        if not callable(self.fn):
            raise TypeError(f"Guardrail function must be callable, got {self.fn!r}")
        out = self.fn(ctx, agent_name, agent_output)
        if inspect.isawaitable(out):
            out = await out
        if not isinstance(out, GuardrailResult):
            raise TypeError(
                f"Guardrail {self.display_name()!r} returned {type(out).__name__}, "
                "expected GuardrailResult"
            )
        return OutputGuardrailRunResult(
            guardrail=self, agent_name=agent_name, agent_output=agent_output, result=out
        )


@dataclass
class OutputGuardrailRunResult:
    guardrail: OutputGuardrail
    agent_name: str
    agent_output: Any
    result: GuardrailResult


class OutputGuardrailTripwire(RuntimeError):
    """Raised when an output guardrail's tripwire fires."""

    def __init__(self, run_result: OutputGuardrailRunResult) -> None:
        self.run_result = run_result
        super().__init__(f"Output guardrail {run_result.guardrail.display_name()!r} tripped")

    @property
    def result(self) -> GuardrailResult:
        return self.run_result.result


# ---------------------------------------------------------------------------
# Decorators
# ---------------------------------------------------------------------------


@overload
def input_guardrail(fn: InputGuardrailFn) -> InputGuardrail: ...


@overload
def input_guardrail(
    *, name: str | None = None, run_in_parallel: bool = True
) -> Callable[[InputGuardrailFn], InputGuardrail]: ...


def input_guardrail(
    fn: InputGuardrailFn | None = None,
    *,
    name: str | None = None,
    run_in_parallel: bool = True,
) -> InputGuardrail | Callable[[InputGuardrailFn], InputGuardrail]:
    """Decorate a sync or async function as an :class:`InputGuardrail`.

    Usable bare (``@input_guardrail``) or with kwargs
    (``@input_guardrail(name="x", run_in_parallel=False)``).
    """

    def wrap(f: InputGuardrailFn) -> InputGuardrail:
        return InputGuardrail(fn=f, name=name, run_in_parallel=run_in_parallel)

    if fn is None:
        return wrap
    return wrap(fn)


@overload
def output_guardrail(fn: OutputGuardrailFn) -> OutputGuardrail: ...


@overload
def output_guardrail(
    *, name: str | None = None
) -> Callable[[OutputGuardrailFn], OutputGuardrail]: ...


def output_guardrail(
    fn: OutputGuardrailFn | None = None, *, name: str | None = None
) -> OutputGuardrail | Callable[[OutputGuardrailFn], OutputGuardrail]:
    """Decorate a sync or async function as an :class:`OutputGuardrail`."""

    def wrap(f: OutputGuardrailFn) -> OutputGuardrail:
        return OutputGuardrail(fn=f, name=name)

    if fn is None:
        return wrap
    return wrap(fn)


# ---------------------------------------------------------------------------
# Runners
# ---------------------------------------------------------------------------


async def run_input_guardrails(
    guardrails: list[InputGuardrail],
    ctx: RunContext,
    agent_name: str,
    payload: Any,
    *,
    raise_on_trip: bool = True,
) -> list[InputGuardrailRunResult]:
    """Run every guardrail concurrently and collect results.

    The first tripped guardrail raises :class:`InputGuardrailTripwire` when
    ``raise_on_trip=True`` (the default). Pending tasks are cancelled.
    """
    if not guardrails:
        return []
    coros = [g.run(ctx, agent_name, payload) for g in guardrails]
    tasks = [asyncio.ensure_future(c) for c in coros]
    results: list[InputGuardrailRunResult] = []
    try:
        for task in asyncio.as_completed(tasks):
            run_result = await task
            results.append(run_result)
            if raise_on_trip and run_result.result.tripwire_triggered:
                for t in tasks:
                    if not t.done():
                        t.cancel()
                raise InputGuardrailTripwire(run_result)
    finally:
        for t in tasks:
            if not t.done():
                t.cancel()
    return results


async def run_output_guardrails(
    guardrails: list[OutputGuardrail],
    ctx: RunContext,
    agent_name: str,
    agent_output: Any,
    *,
    raise_on_trip: bool = True,
) -> list[OutputGuardrailRunResult]:
    """Run output guardrails sequentially against the agent's final output."""
    results: list[OutputGuardrailRunResult] = []
    for g in guardrails:
        run_result = await g.run(ctx, agent_name, agent_output)
        results.append(run_result)
        if raise_on_trip and run_result.result.tripwire_triggered:
            raise OutputGuardrailTripwire(run_result)
    return results


# ---------------------------------------------------------------------------
# Tool guardrails — coarser, three-way behaviour
# ---------------------------------------------------------------------------


@dataclass
class ToolGuardrailAction(Generic[T]):
    """Decision produced by a tool guardrail.

    Use the class-method factories rather than constructing directly::

        ToolGuardrailAction.allow()
        ToolGuardrailAction.reject_with("This tool can't see PII")
        ToolGuardrailAction.raise_exception(reason="Quota exceeded")
    """

    behavior: str  # "allow" | "reject_content" | "raise_exception"
    rejection_message: str | None = None
    reason: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def allow(cls, **metadata: Any) -> "ToolGuardrailAction[T]":
        return cls(behavior="allow", metadata=dict(metadata))

    @classmethod
    def reject_with(cls, message: str, **metadata: Any) -> "ToolGuardrailAction[T]":
        return cls(behavior="reject_content", rejection_message=message, metadata=dict(metadata))

    @classmethod
    def raise_exception(
        cls, *, reason: str = "tool_guardrail", **metadata: Any
    ) -> "ToolGuardrailAction[T]":
        return cls(behavior="raise_exception", reason=reason, metadata=dict(metadata))

    @property
    def is_allow(self) -> bool:
        return self.behavior == "allow"

    @property
    def is_reject_content(self) -> bool:
        return self.behavior == "reject_content"

    @property
    def is_raise_exception(self) -> bool:
        return self.behavior == "raise_exception"
