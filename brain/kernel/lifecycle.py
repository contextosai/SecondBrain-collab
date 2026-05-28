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
import logging
from collections.abc import Iterable
from typing import Any

from brain.kernel.hook_registry import HookRegistry, get_hook_registry
from brain.kernel.hooks import (
    HookEvent,
    PostToolUsePayload,
    PreToolUsePayload,
    SessionStartPayload,
    StopPayload,
    SubagentStartPayload,
    SubagentStopPayload,
    UserPromptSubmitPayload,
)
from brain.kernel.run_context import RunContext

__all__ = [
    "AgentHooks",
    "EventBridgeHooks",
    "HookChain",
    "RunHooks",
    "make_event_bridge_chain",
]

_LOG = logging.getLogger("brain.kernel.lifecycle")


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


# ---------------------------------------------------------------------------
# Event bridge: translate existing :class:`RunHooks` callbacks into the
# Wave-3C event-hook taxonomy (:mod:`brain.kernel.hooks` +
# :class:`brain.kernel.hook_registry.HookRegistry`).
#
# Why a bridge? The runner already fires ``on_run_start``,
# ``on_run_end``, ``on_tool_start``, ``on_tool_end`` etc. Rather than
# editing the runner (owned by Wave 3A) we attach this bridge into the
# existing :class:`HookChain` so the new event bus comes online for
# free. Subagent start/stop and user-prompt-submit lack a 1:1 lifecycle
# event today — they're surfaced via direct
# :meth:`HookRegistry.dispatch` calls from
# :mod:`brain.kernel.agent_as_tool` and the runner's prompt accept path
# (wired in Wave 3A/3B follow-ups). For tool start/stop the bridge does
# carry the existing call_id so audit consumers can correlate.
#
# Compaction events bracket the persisting work in
# :mod:`brain.kernel.session_compactor` (not in this file) because the
# pre/post seq window is only known there.
# ---------------------------------------------------------------------------


class EventBridgeHooks(RunHooks):
    """Bridge :class:`RunHooks` callbacks into the event-hook taxonomy.

    Construct with the desired :class:`HookRegistry` (defaults to the
    process singleton) and a default per-hook ``timeout_s``. Add the
    instance to a :class:`HookChain` and every lifecycle event becomes
    a typed event-bus dispatch with the same back-compat that any other
    chained hook gets.

    The bridge is **fail-soft**: a dispatch error is logged at WARNING
    and never re-raised. The underlying registry already wraps each
    individual hook in its own exception isolation, so the only way
    ``dispatch`` raises is on programmer error (bad payload type) —
    which we swallow here so a misconfigured event subscriber can't
    break a run.
    """

    def __init__(
        self,
        registry: HookRegistry | None = None,
        *,
        timeout_s: float | None = None,
    ) -> None:
        self._registry = registry or get_hook_registry()
        self._timeout_s = timeout_s

    @property
    def registry(self) -> HookRegistry:
        return self._registry

    async def _emit(self, event: HookEvent, payload: Any) -> None:
        try:
            kwargs: dict[str, Any] = {}
            if self._timeout_s is not None:
                kwargs["timeout_s"] = self._timeout_s
            await self._registry.dispatch(event, payload, **kwargs)
        except Exception as exc:  # noqa: BLE001 — fail-soft per docstring
            _LOG.warning(
                "event bridge dispatch failed: event=%s err=%s",
                event,
                exc,
            )

    async def on_run_start(self, ctx: RunContext, agent_name: str, input: Any) -> None:
        await self._emit(
            HookEvent.SESSION_START,
            SessionStartPayload(
                event=HookEvent.SESSION_START,
                run_id=str(getattr(ctx, "run_id", "") or ""),
                agent_name=agent_name,
                session_id=str(getattr(ctx, "session_id", "") or ""),
                initial_prompt=str(input) if input is not None else None,
            ),
        )
        # The first user prompt is also "submitted" at run start — fire
        # USER_PROMPT_SUBMIT here so subscribers see it without
        # needing a separate emit point in the runner's prompt-accept
        # path. Multi-turn prompts (added via session.add_items mid-run)
        # remain the responsibility of the runner once Wave 3A wires
        # that emit point.
        if input is not None:
            await self._emit(
                HookEvent.USER_PROMPT_SUBMIT,
                UserPromptSubmitPayload(
                    event=HookEvent.USER_PROMPT_SUBMIT,
                    run_id=str(getattr(ctx, "run_id", "") or ""),
                    agent_name=agent_name,
                    prompt=str(input),
                ),
            )

    async def on_run_end(self, ctx: RunContext, agent_name: str, output: Any) -> None:
        # _finalize_failure stamps ``run_error`` on ctx.metadata when a
        # run terminates abnormally. Use that to mark success=False so
        # subscribers can distinguish clean stops from aborts.
        meta = getattr(ctx, "metadata", None) or {}
        run_error = meta.get("run_error") if isinstance(meta, dict) else None
        turn_count = int(meta.get("turn_count", 0)) if isinstance(meta, dict) else 0
        await self._emit(
            HookEvent.STOP,
            StopPayload(
                event=HookEvent.STOP,
                run_id=str(getattr(ctx, "run_id", "") or ""),
                agent_name=agent_name,
                success=run_error is None,
                final_output=str(output) if output is not None else None,
                turn_count=turn_count,
                error=str(run_error) if run_error is not None else None,
            ),
        )

    async def on_tool_start(
        self,
        ctx: RunContext,
        agent_name: str,
        tool_name: str,
        tool_args: dict[str, Any],
        call_id: str | None = None,
    ) -> None:
        await self._emit(
            HookEvent.PRE_TOOL_USE,
            PreToolUsePayload(
                event=HookEvent.PRE_TOOL_USE,
                run_id=str(getattr(ctx, "run_id", "") or ""),
                agent_name=agent_name,
                tool_name=tool_name,
                call_id=call_id,
                arguments=dict(tool_args or {}),
            ),
        )

    async def on_tool_end(
        self,
        ctx: RunContext,
        agent_name: str,
        tool_name: str,
        result: Any,
        call_id: str | None = None,
    ) -> None:
        # Result shape is provider-dependent; best-effort feature-detect.
        success = bool(getattr(result, "success", True))
        error = getattr(result, "error", None)
        latency = float(getattr(result, "latency_ms", 0.0) or 0.0)
        output = getattr(result, "output", result)
        await self._emit(
            HookEvent.POST_TOOL_USE,
            PostToolUsePayload(
                event=HookEvent.POST_TOOL_USE,
                run_id=str(getattr(ctx, "run_id", "") or ""),
                agent_name=agent_name,
                tool_name=tool_name,
                call_id=call_id,
                success=success,
                error=str(error) if error else None,
                output=output,
                latency_ms=latency,
            ),
        )


def make_event_bridge_chain(
    *extra: _LifecycleBase,
    registry: HookRegistry | None = None,
    timeout_s: float | None = None,
) -> HookChain:
    """Convenience: return a :class:`HookChain` that fans out to the
    event bridge plus any extra :class:`_LifecycleBase` you pass in.

    Most callers will want this once at bootstrap to graft the event
    bus onto the existing runner-driven hook fan-out::

        chain = make_event_bridge_chain(MyMetricsHooks(), MyAuditHooks())
        runner = Runner(..., hooks=chain)
    """
    bridge = EventBridgeHooks(registry=registry, timeout_s=timeout_s)
    return HookChain([bridge, *extra])


# Convenience helpers for the call sites (compaction + subagent paths)
# that can't pipe through :class:`EventBridgeHooks` because they're not
# routed via the lifecycle fan-out. Both are thin wrappers around
# :meth:`HookRegistry.dispatch`; they exist so callers don't repeat
# the import + payload-construct dance.


async def emit_subagent_start(
    *,
    run_id: str,
    agent_name: str,
    subagent_name: str,
    subagent_session_id: str,
    parent_call_id: str | None = None,
    registry: HookRegistry | None = None,
    timeout_s: float | None = None,
) -> list:
    """Fire :data:`HookEvent.SUBAGENT_START`. Returns the outcome list."""
    reg = registry or get_hook_registry()
    payload = SubagentStartPayload(
        event=HookEvent.SUBAGENT_START,
        run_id=run_id,
        agent_name=agent_name,
        subagent_name=subagent_name,
        subagent_session_id=subagent_session_id,
        parent_call_id=parent_call_id,
    )
    kwargs: dict[str, Any] = {}
    if timeout_s is not None:
        kwargs["timeout_s"] = timeout_s
    return await reg.dispatch(HookEvent.SUBAGENT_START, payload, **kwargs)


async def emit_subagent_stop(
    *,
    run_id: str,
    agent_name: str,
    subagent_name: str,
    subagent_session_id: str,
    success: bool = True,
    final_output: str | None = None,
    registry: HookRegistry | None = None,
    timeout_s: float | None = None,
) -> list:
    """Fire :data:`HookEvent.SUBAGENT_STOP`. Returns the outcome list."""
    reg = registry or get_hook_registry()
    payload = SubagentStopPayload(
        event=HookEvent.SUBAGENT_STOP,
        run_id=run_id,
        agent_name=agent_name,
        subagent_name=subagent_name,
        subagent_session_id=subagent_session_id,
        success=success,
        final_output=final_output,
    )
    kwargs: dict[str, Any] = {}
    if timeout_s is not None:
        kwargs["timeout_s"] = timeout_s
    return await reg.dispatch(HookEvent.SUBAGENT_STOP, payload, **kwargs)


__all__ += ["emit_subagent_start", "emit_subagent_stop"]
