"""Tests for FunctionTool + @tool decorator."""

from __future__ import annotations

import pytest

from brain.kernel.guardrails import ToolGuardrailAction
from brain.kernel.run_context import RunContext
from brain.kernel.tool import FunctionTool, ToolExecutionError, tool


def _ctx() -> RunContext:
    return RunContext(agent_name="t")


# ---------------------------------------------------------------------------
# Decorator forms
# ---------------------------------------------------------------------------


def test_bare_decorator_produces_function_tool():
    @tool
    def add(a: int, b: int) -> int:
        """Add two integers.

        Args:
            a: first.
            b: second.
        """
        return a + b

    assert isinstance(add, FunctionTool)
    assert add.name == "add"
    assert "first." in add.params_json_schema["properties"]["a"]["description"]
    assert set(add.params_json_schema["required"]) == {"a", "b"}


def test_kwarg_decorator_overrides_name_and_description():
    @tool(name="custom_add", description="custom")
    def add(a: int, b: int) -> int:
        return a + b

    assert add.name == "custom_add"
    assert add.description == "custom"


# ---------------------------------------------------------------------------
# Direct call still works
# ---------------------------------------------------------------------------


def test_function_tool_is_still_callable_directly():
    @tool
    def add(a: int, b: int) -> int:
        return a + b

    assert add(2, 3) == 5


# ---------------------------------------------------------------------------
# Schema-driven invoke
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_invoke_validates_arguments():
    @tool
    def add(a: int, b: int) -> int:
        return a + b

    result = await add.invoke(_ctx(), {"a": 2, "b": 3})
    assert result == 5


@pytest.mark.asyncio
async def test_invoke_rejects_bad_arguments():
    @tool
    def add(a: int, b: int) -> int:
        return a + b

    with pytest.raises(ToolExecutionError, match="argument validation"):
        await add.invoke(_ctx(), {"a": "not_an_int", "b": 3})


@pytest.mark.asyncio
async def test_invoke_with_run_context_injection():
    @tool
    def whoami(ctx: RunContext, hint: str) -> str:
        return f"{ctx.agent_name}:{hint}"

    assert whoami.takes_context is True
    result = await whoami.invoke(_ctx(), {"hint": "x"})
    assert result == "t:x"


@pytest.mark.asyncio
async def test_invoke_awaits_async_function():
    @tool
    async def echo(msg: str) -> str:
        return f"echo:{msg}"

    assert await echo.invoke(_ctx(), {"msg": "hi"}) == "echo:hi"


@pytest.mark.asyncio
async def test_invoke_wraps_function_errors():
    @tool
    def broken() -> None:
        raise ValueError("boom")

    with pytest.raises(ToolExecutionError, match="boom"):
        await broken.invoke(_ctx(), {})


# ---------------------------------------------------------------------------
# Approval predicate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_needs_approval_static_bool():
    @tool(needs_approval=True)
    def t() -> str:
        return "ok"

    assert await t.resolve_needs_approval(_ctx(), {}) is True


@pytest.mark.asyncio
async def test_needs_approval_predicate():
    @tool(needs_approval=lambda ctx, args: args.get("danger", False))
    def t(danger: bool = False) -> str:
        return "ok"

    assert await t.resolve_needs_approval(_ctx(), {"danger": True}) is True
    assert await t.resolve_needs_approval(_ctx(), {}) is False


@pytest.mark.asyncio
async def test_needs_approval_async_predicate():
    async def pred(ctx, args):
        return True

    @tool(needs_approval=pred)
    def t() -> str:
        return "ok"

    assert await t.resolve_needs_approval(_ctx(), {}) is True


# ---------------------------------------------------------------------------
# Tool-level guardrails
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_input_guardrail_reject_returns_action():
    def block(ctx, name, args):
        if args.get("forbidden"):
            return ToolGuardrailAction.reject_with("nope")
        return ToolGuardrailAction.allow()

    @tool(input_guardrails=[block])
    def t(forbidden: bool = False) -> str:
        return "ran"

    action = await t.run_input_guardrails(_ctx(), {"forbidden": True})
    assert action is not None and action.is_reject_content
    assert action.rejection_message == "nope"

    assert await t.run_input_guardrails(_ctx(), {}) is None


@pytest.mark.asyncio
async def test_input_guardrail_wrong_return_type_rejected():
    @tool(input_guardrails=[lambda ctx, name, args: "not an action"])
    def t() -> str:
        return "ok"

    with pytest.raises(TypeError, match="ToolGuardrailAction"):
        await t.run_input_guardrails(_ctx(), {})


@pytest.mark.asyncio
async def test_output_guardrail_runs_against_result():
    def check(ctx, name, result):
        return (
            ToolGuardrailAction.reject_with("too long")
            if len(str(result)) > 5
            else ToolGuardrailAction.allow()
        )

    @tool(output_guardrails=[check])
    def t() -> str:
        return "ok"

    assert await t.run_output_guardrails(_ctx(), "ok") is None
    rejected = await t.run_output_guardrails(_ctx(), "way too long")
    assert rejected is not None and rejected.is_reject_content
