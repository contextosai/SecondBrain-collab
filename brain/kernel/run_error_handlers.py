"""Typed handlers for recoverable agent-run errors.

A run can fail for reasons that are not exceptional — a turn-limit
overrun, a tool-budget exhaustion, or a model refusal — where the
sensible thing is to convert the failure into a graceful final output
rather than propagate an exception. This module gives the runtime a
small registry of typed handlers keyed by error *kind*.

Three kinds are predefined:

* ``"max_turns"`` — the run exhausted its turn budget without producing
  a final output.
* ``"budget_exhausted"`` — a :class:`RunBudget` limit (tool calls, cost,
  latency, prompt tokens) tripped mid-run.
* ``"model_refusal"`` — the model refused to answer (e.g. a structured
  safety refusal).

Handlers receive a :class:`RunErrorHandlerInput` containing the live
:class:`RunContext`, the captured error, and a snapshot of run data
(input, accumulated items, last tool result). They return one of:

* a :class:`RunErrorHandlerResult` — the canonical form
* a plain dict with at least ``"final_output"`` — sugar
* any other value — used directly as ``final_output``
* ``None`` — meaning "I don't want to handle this; re-raise"

The ``include_in_history`` flag controls whether the synthetic final
output is appended to the session transcript. Set it to ``False`` for
internal-only fallbacks the user shouldn't see in their history.

Example::

    from brain.kernel.run_error_handlers import (
        ErrorKind,
        RunErrorHandlerResult,
        RunErrorHandlers,
    )

    def on_max_turns(input):
        return RunErrorHandlerResult(
            final_output=f"Stopped after {input.run_data.turn_count} turns.",
            include_in_history=True,
        )

    handlers = RunErrorHandlers(max_turns=on_max_turns)
    result = await handlers.invoke(ErrorKind.MAX_TURNS, run_error_input)
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from brain.kernel.run_context import RunContext

__all__ = [
    "ErrorKind",
    "RunErrorData",
    "RunErrorHandler",
    "RunErrorHandlerInput",
    "RunErrorHandlerResult",
    "RunErrorHandlers",
]


class ErrorKind(str, Enum):
    MAX_TURNS = "max_turns"
    BUDGET_EXHAUSTED = "budget_exhausted"
    MODEL_REFUSAL = "model_refusal"


@dataclass
class RunErrorData:
    """Snapshot of the run at the moment of failure."""

    input: Any
    new_items: list[Any] = field(default_factory=list)
    history: list[Any] = field(default_factory=list)
    raw_responses: list[Any] = field(default_factory=list)
    last_agent: str | None = None
    turn_count: int = 0


@dataclass
class RunErrorHandlerInput:
    error: BaseException
    context: RunContext
    run_data: RunErrorData


@dataclass
class RunErrorHandlerResult:
    final_output: Any
    include_in_history: bool = True


RunErrorHandler = Callable[
    [RunErrorHandlerInput],
    "RunErrorHandlerResult | Mapping[str, Any] | Any | None | Awaitable[Any]",
]


def _normalise(result: Any) -> RunErrorHandlerResult | None:
    if result is None:
        return None
    if isinstance(result, RunErrorHandlerResult):
        return result
    if isinstance(result, Mapping) and "final_output" in result:
        return RunErrorHandlerResult(
            final_output=result["final_output"],
            include_in_history=bool(result.get("include_in_history", True)),
        )
    return RunErrorHandlerResult(final_output=result, include_in_history=True)


@dataclass
class RunErrorHandlers:
    """A small dispatch table of typed error handlers."""

    max_turns: RunErrorHandler | None = None
    budget_exhausted: RunErrorHandler | None = None
    model_refusal: RunErrorHandler | None = None

    def get(self, kind: ErrorKind | str) -> RunErrorHandler | None:
        key = ErrorKind(kind) if not isinstance(kind, ErrorKind) else kind
        if key is ErrorKind.MAX_TURNS:
            return self.max_turns
        if key is ErrorKind.BUDGET_EXHAUSTED:
            return self.budget_exhausted
        if key is ErrorKind.MODEL_REFUSAL:
            return self.model_refusal
        return None

    async def invoke(
        self, kind: ErrorKind | str, payload: RunErrorHandlerInput
    ) -> RunErrorHandlerResult | None:
        """Dispatch *payload* to the handler for *kind*, awaiting if needed.

        Returns ``None`` when there is no registered handler or the
        handler returned ``None`` (signalling "don't suppress").
        """
        handler = self.get(kind)
        if handler is None:
            return None
        result = handler(payload)
        if inspect.isawaitable(result):
            result = await result
        return _normalise(result)
