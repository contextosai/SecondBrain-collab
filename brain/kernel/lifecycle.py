"""Lifecycle hooks for the agent run loop.

Two complementary surfaces:

* :class:`RunHooks` — fires for *every* agent in the run. Use this for
  cross-cutting concerns (tracing, telemetry, cost accounting, audit
  logs) that apply regardless of which agent is active.
* :class:`AgentHooks` — fires only when its bound agent is the active
  one. Attach one per agent for per-agent logging, prompt mutation, or
  domain-specific observability.

Both classes are *base classes with no-op defaults*. Subclass and
override only the events you care about. All methods are async; the
runtime awaits each call inline.

Available events
----------------

* ``on_run_start(ctx, agent_name, input)`` — fires once at run start
* ``on_run_end(ctx, agent_name, output)`` — fires once at run end
* ``on_agent_start(ctx, agent_name)`` — fires every time the active
  agent changes (including the first activation)
* ``on_agent_end(ctx, agent_name, output)`` — fires when an agent emits a
  final output (handoff or terminal)
* ``on_llm_start(ctx, agent_name, system_prompt, input_items)`` — just
  before an LLM call
* ``on_llm_end(ctx, agent_name, response)`` — right after an LLM
  response returns
* ``on_tool_start(ctx, agent_name, tool_name, tool_args)``
* ``on_tool_end(ctx, agent_name, tool_name, result)``
* ``on_handoff(ctx, from_agent, to_agent)`` — agent transition
* ``on_guardrail_tripped(ctx, agent_name, guardrail_name, output_info)``

Compose multiple hook objects with :class:`HookChain`::

    chain = HookChain([AuditHooks(), MetricsHooks(), MyHooks()])
    await chain.on_tool_start(ctx, "agent", "vector.search", {"q": "x"})
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Iterable
from typing import Any

from brain.kernel.run_context import RunContext

__all__ = ["AgentHooks", "HookChain", "RunHooks"]


# Methods that gained a trailing ``call_id`` parameter in slice 20.
# HookChain may need to drop it before invoking a legacy override that
# hasn't been updated to accept it.
_METHODS_WITH_OPTIONAL_TAIL: frozenset[str] = frozenset({"on_tool_start", "on_tool_end"})


def _accepts_call_id(method: Any) -> bool:
    """Return True if *method* accepts a ``call_id`` keyword or variadic args."""
    try:
        sig = inspect.signature(method)
    except (TypeError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return True  # play safe: assume modern signature
    for param in sig.parameters.values():
        if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            return True
        if param.name == "call_id":
            return True
    return False


class _LifecycleBase:
    async def on_run_start(self, ctx: RunContext, agent_name: str, input: Any) -> None: ...

    async def on_run_end(self, ctx: RunContext, agent_name: str, output: Any) -> None: ...

    async def on_agent_start(self, ctx: RunContext, agent_name: str) -> None: ...

    async def on_agent_end(self, ctx: RunContext, agent_name: str, output: Any) -> None: ...

    async def on_llm_start(
        self,
        ctx: RunContext,
        agent_name: str,
        system_prompt: str | None,
        input_items: list[Any],
    ) -> None: ...

    async def on_llm_end(self, ctx: RunContext, agent_name: str, response: Any) -> None: ...

    async def on_tool_start(
        self,
        ctx: RunContext,
        agent_name: str,
        tool_name: str,
        tool_args: dict[str, Any],
        call_id: str | None = None,
    ) -> None: ...

    async def on_tool_end(
        self,
        ctx: RunContext,
        agent_name: str,
        tool_name: str,
        result: Any,
        call_id: str | None = None,
    ) -> None: ...

    async def on_handoff(
        self,
        ctx: RunContext,
        from_agent: str,
        to_agent: str,
    ) -> None: ...

    async def on_guardrail_tripped(
        self,
        ctx: RunContext,
        agent_name: str,
        guardrail_name: str,
        output_info: Any,
    ) -> None: ...


class RunHooks(_LifecycleBase):
    """Hooks invoked for every agent in a run.

    Subclass and override the methods you want; defaults are no-ops.
    """


class AgentHooks(_LifecycleBase):
    """Hooks invoked only when their bound agent is active.

    Typically stored on an agent definition and dispatched by the
    runtime before/after that agent runs.
    """


class HookChain(_LifecycleBase):
    """Fan-out hooks to many delegates, in registration order.

    Each event awaits its delegates sequentially so the call order is
    deterministic. Exceptions from one delegate do not suppress the
    others — they are re-raised after the remaining delegates have run.
    """

    def __init__(self, hooks: Iterable[_LifecycleBase]) -> None:
        self._hooks: tuple[_LifecycleBase, ...] = tuple(hooks)
        # Cache of (hook id, method name) → accepts trailing ``call_id``.
        # Lets legacy overrides without the new param still work cleanly
        # without paying inspect.signature() on every event.
        self._accepts_tail: dict[tuple[int, str], bool] = {}

    @property
    def hooks(self) -> tuple[_LifecycleBase, ...]:
        return self._hooks

    async def _fan_out(self, method_name: str, *args: Any) -> None:
        errors: list[BaseException] = []
        for hook in self._hooks:
            method = getattr(hook, method_name)
            call_args = args
            if method_name in _METHODS_WITH_OPTIONAL_TAIL:
                key = (id(hook), method_name)
                accepts = self._accepts_tail.get(key)
                if accepts is None:
                    accepts = _accepts_call_id(method)
                    self._accepts_tail[key] = accepts
                if not accepts and args:
                    call_args = args[:-1]
            try:
                await method(*call_args)
            except Exception as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
                # Collect and re-raise via ExceptionGroup below. Narrowed
                # from BaseException so KeyboardInterrupt / SystemExit
                # propagate immediately and break the hook fan-out loop
                # instead of being stockpiled with other failures.
                errors.append(exc)
        if not errors:
            return
        if len(errors) == 1:
            raise errors[0]
        raise ExceptionGroup(f"{method_name} hook failures", errors)

    async def on_run_start(self, ctx: RunContext, agent_name: str, input: Any) -> None:
        await self._fan_out("on_run_start", ctx, agent_name, input)

    async def on_run_end(self, ctx: RunContext, agent_name: str, output: Any) -> None:
        await self._fan_out("on_run_end", ctx, agent_name, output)

    async def on_agent_start(self, ctx: RunContext, agent_name: str) -> None:
        await self._fan_out("on_agent_start", ctx, agent_name)

    async def on_agent_end(self, ctx: RunContext, agent_name: str, output: Any) -> None:
        await self._fan_out("on_agent_end", ctx, agent_name, output)

    async def on_llm_start(
        self,
        ctx: RunContext,
        agent_name: str,
        system_prompt: str | None,
        input_items: list[Any],
    ) -> None:
        await self._fan_out("on_llm_start", ctx, agent_name, system_prompt, input_items)

    async def on_llm_end(self, ctx: RunContext, agent_name: str, response: Any) -> None:
        await self._fan_out("on_llm_end", ctx, agent_name, response)

    async def on_tool_start(
        self,
        ctx: RunContext,
        agent_name: str,
        tool_name: str,
        tool_args: dict[str, Any],
        call_id: str | None = None,
    ) -> None:
        await self._fan_out("on_tool_start", ctx, agent_name, tool_name, tool_args, call_id)

    async def on_tool_end(
        self,
        ctx: RunContext,
        agent_name: str,
        tool_name: str,
        result: Any,
        call_id: str | None = None,
    ) -> None:
        await self._fan_out("on_tool_end", ctx, agent_name, tool_name, result, call_id)

    async def on_handoff(self, ctx: RunContext, from_agent: str, to_agent: str) -> None:
        await self._fan_out("on_handoff", ctx, from_agent, to_agent)

    async def on_guardrail_tripped(
        self,
        ctx: RunContext,
        agent_name: str,
        guardrail_name: str,
        output_info: Any,
    ) -> None:
        await self._fan_out("on_guardrail_tripped", ctx, agent_name, guardrail_name, output_info)


# Defensive shim for runtimes that may pass a sync function where a
# coroutine is expected — collapses both to a single awaitable form.
async def _maybe_await(value: Any) -> Any:
    if asyncio.iscoroutine(value) or asyncio.isfuture(value):
        return await value
    return value
