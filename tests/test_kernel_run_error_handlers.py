"""Tests for typed run-error handlers."""

from __future__ import annotations

import pytest

from brain.kernel.run_context import RunContext
from brain.kernel.run_error_handlers import (
    ErrorKind,
    RunErrorData,
    RunErrorHandlerInput,
    RunErrorHandlerResult,
    RunErrorHandlers,
)


def _input(error: Exception) -> RunErrorHandlerInput:
    return RunErrorHandlerInput(
        error=error,
        context=RunContext(agent_name="test"),
        run_data=RunErrorData(input="prompt", turn_count=3),
    )


@pytest.mark.asyncio
async def test_missing_handler_returns_none():
    handlers = RunErrorHandlers()
    result = await handlers.invoke(ErrorKind.MAX_TURNS, _input(RuntimeError("boom")))
    assert result is None


@pytest.mark.asyncio
async def test_handler_returning_typed_result_passthrough():
    def on_max_turns(payload):
        assert payload.run_data.turn_count == 3
        return RunErrorHandlerResult(final_output="stopped", include_in_history=False)

    handlers = RunErrorHandlers(max_turns=on_max_turns)
    result = await handlers.invoke(ErrorKind.MAX_TURNS, _input(RuntimeError("turns")))
    assert result.final_output == "stopped"
    assert result.include_in_history is False


@pytest.mark.asyncio
async def test_handler_returning_dict_sugar():
    def on_refusal(payload):
        return {"final_output": "denied", "include_in_history": False}

    handlers = RunErrorHandlers(model_refusal=on_refusal)
    result = await handlers.invoke(ErrorKind.MODEL_REFUSAL, _input(RuntimeError("nope")))
    assert result.final_output == "denied"
    assert result.include_in_history is False


@pytest.mark.asyncio
async def test_handler_returning_bare_value_wrapped():
    def on_budget(payload):
        return "budget hit"

    handlers = RunErrorHandlers(budget_exhausted=on_budget)
    result = await handlers.invoke(ErrorKind.BUDGET_EXHAUSTED, _input(RuntimeError("$")))
    assert result.final_output == "budget hit"
    assert result.include_in_history is True


@pytest.mark.asyncio
async def test_handler_returning_none_signals_no_suppression():
    def on_max_turns(payload):
        return None

    handlers = RunErrorHandlers(max_turns=on_max_turns)
    result = await handlers.invoke(ErrorKind.MAX_TURNS, _input(RuntimeError("turns")))
    assert result is None


@pytest.mark.asyncio
async def test_async_handler_awaited():
    async def on_refusal(payload):
        return RunErrorHandlerResult(final_output="async ok")

    handlers = RunErrorHandlers(model_refusal=on_refusal)
    result = await handlers.invoke(ErrorKind.MODEL_REFUSAL, _input(RuntimeError("x")))
    assert result.final_output == "async ok"


@pytest.mark.asyncio
async def test_kind_accepts_string_alias():
    def on_max_turns(payload):
        return RunErrorHandlerResult(final_output="ok")

    handlers = RunErrorHandlers(max_turns=on_max_turns)
    result = await handlers.invoke("max_turns", _input(RuntimeError("x")))
    assert result.final_output == "ok"


def test_get_returns_correct_handler():
    def stub(payload):
        return None

    handlers = RunErrorHandlers(max_turns=stub, model_refusal=stub)
    assert handlers.get(ErrorKind.MAX_TURNS) is stub
    assert handlers.get(ErrorKind.MODEL_REFUSAL) is stub
    assert handlers.get(ErrorKind.BUDGET_EXHAUSTED) is None
