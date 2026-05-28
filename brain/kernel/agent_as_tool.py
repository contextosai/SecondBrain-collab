"""Expose an :class:`AgentDefinition` as a callable :class:`FunctionTool`.

A *handoff* hands the entire conversation over to another agent —
control does not return to the caller. By contrast, *agent-as-tool*
spins up a fresh sub-run of another agent for one specific question,
returns the result to the calling agent, and resumes the original
conversation. It is the natural primitive for delegation patterns
("Hand this off to my research sub-agent and bring the answer back").

The wrapper builds a :class:`FunctionTool` whose JSON-input schema is
a single ``{"input": str}`` field (the question to ask the sub-agent)
plus optional ``output_extractor`` to choose what to return — by
default the sub-run's ``final_output`` is returned as text; pass an
extractor to surface the full transcript, the last tool call result,
or any other facet.

The sub-runner is decoupled via :class:`SubRunFn` so the kernel does
not have to know about the concrete Runner — tests can pass a fake
sub-runner that returns canned :class:`RunResult` values.

Example::

    from brain.kernel.agent_as_tool import agent_as_tool, default_sub_runner
    from brain.kernel.runner import Runner

    research = AgentDefinition(name="research", instructions="research things")
    research_tool = agent_as_tool(
        research,
        sub_runner=default_sub_runner(model_call_fn),
        tool_name="ask_researcher",
        description="Ask the research sub-agent a question. Returns its answer.",
    )

    triage = AgentDefinition(name="triage", tools=[research_tool])
    result = await Runner.run(triage, "what is X?", model_call_fn=model_call_fn)
"""

from __future__ import annotations

import contextvars
import inspect
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.agent_graph_store import AgentGraphStore, SpawnEdgeStatus
from brain.kernel.function_schema import function_schema
from brain.kernel.items import SubagentStartItem, SubagentStopItem
from brain.kernel.lifecycle import emit_subagent_start, emit_subagent_stop
from brain.kernel.run_context import RunContext
from brain.kernel.run_result import RunResult
from brain.kernel.tool import FunctionTool

__all__ = [
    "AGENT_GRAPH_STORE_KEY",
    "OutputExtractor",
    "SubRunFn",
    "agent_as_tool",
    "default_sub_runner",
    "outer_call_id",
    "reset_outer_call_id",
    "set_outer_call_id",
]


_LOG = logging.getLogger(__name__)


# Sentinel key on RunContext.metadata that carries the parent run's
# :class:`AgentGraphStore` through the tool boundary. KernelBootstrap
# (and any caller that wants ledgering) writes to this slot before
# launching the runner; agent_as_tool's wrapper reads it. Absent slot =
# silent skip — the ledger is an opt-in concern.
AGENT_GRAPH_STORE_KEY = "__agent_graph_store__"


# Contextvar surfacing the outermost tool call_id at the moment a
# sub-agent is about to be spawned. The runner has the call_id when it
# invokes a FunctionTool (``tool.invoke(ctx, args)`` is called inside
# ``_invoke_tool_collected`` with a known ``call.call_id``) but does
# not pass it through the tool API. To avoid a runner change here, we
# expose a ``set_outer_call_id`` helper any caller can use to stash it
# before invocation — Wave 2 left this as a TODO; Wave 3B introduces
# the slot. If unset, ``parent_call_id`` stays ``None`` (the current
# behaviour).
_outer_call_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "kernel_outer_call_id", default=None
)


def set_outer_call_id(call_id: str | None) -> contextvars.Token[str | None]:
    """Stash *call_id* as the active outer call_id for the current context.

    Returns the token so callers can ``reset`` after the inner
    invocation returns, restoring the previous value. Intended for
    library code that has the call_id (the runner, an MCP server, a
    test harness) and wants to make it visible to deeply-nested
    primitives without threading a new parameter.
    """
    return _outer_call_id_var.set(call_id)


def outer_call_id() -> str | None:
    """Return the currently-set outer call_id, or ``None`` when unset."""
    return _outer_call_id_var.get()


def reset_outer_call_id(token: contextvars.Token[str | None]) -> None:
    """Restore the outer call_id to its previous value using *token*.

    Pairs with :func:`set_outer_call_id`. Safe to call once per token.
    """
    _outer_call_id_var.reset(token)


class SubRunFn(Protocol):
    """An async callable that runs *agent* once with *input* and returns a result."""

    def __call__(
        self, agent: AgentDefinition, input: str, *, ctx: RunContext
    ) -> Awaitable[RunResult]: ...


OutputExtractor = Callable[[RunResult], "Any | Awaitable[Any]"]
"""Maps a sub-run's :class:`RunResult` to whatever the caller wants returned."""


def default_sub_runner(model_call_fn: Any, **runner_kwargs: Any) -> SubRunFn:
    """Build a :class:`SubRunFn` that delegates to :class:`Runner`.

    Defers the import so this module stays free of cycles. Extra
    ``runner_kwargs`` (``session``, ``agent_registry``, ``config``)
    flow through unchanged.
    """
    from brain.kernel.runner import Runner

    async def _sub(agent: AgentDefinition, input: str, *, ctx: RunContext) -> RunResult:
        return await Runner.run(
            agent,
            input,
            model_call_fn=model_call_fn,
            ctx=ctx,
            **runner_kwargs,
        )

    return _sub


def agent_as_tool(
    agent: AgentDefinition,
    *,
    sub_runner: SubRunFn,
    tool_name: str | None = None,
    description: str | None = None,
    output_extractor: OutputExtractor | None = None,
) -> FunctionTool:
    """Wrap *agent* so a caller agent can invoke it like a tool.

    Returns a :class:`FunctionTool` named ``tool_name`` (default:
    ``ask_<agent.name>``). The schema is ``{"input": str}``. On
    invocation the sub-runner is called with a *fresh* sub-context
    derived from the caller's ``RunContext`` so the sub-run can't
    accidentally consume the caller's budget — pass an explicit
    ``ctx`` if you want shared accounting.
    """
    sub_name = tool_name or f"ask_{agent.name}"
    sub_description = description or (
        f"Delegate to the {agent.name!r} sub-agent. Pass the question or "
        "instruction as ``input``; the sub-agent's final answer is returned."
    )

    async def _invoke(parent_ctx: RunContext, input: str) -> Any:
        # Spawn a sub-context tied to the parent for tracing but with
        # its own budget so the sub-run is sandboxed. The parent's
        # emission sink (when present) is *not* propagated through
        # ``metadata`` — the sub-runner builds its own sink for the
        # sub-session. We only mirror the start/stop transitions on
        # the parent so a replay of the parent shows when the
        # delegation happened.
        sink = parent_ctx.metadata.get("__emission_sink__")
        graph_store: AgentGraphStore | None = parent_ctx.metadata.get(AGENT_GRAPH_STORE_KEY)
        sub_metadata = {
            k: v
            for k, v in parent_ctx.metadata.items()
            if k not in ("__emission_sink__", AGENT_GRAPH_STORE_KEY)
        }
        sub_metadata.update(
            parent_run_id=parent_ctx.run_id,
            parent_trace_id=parent_ctx.trace_id,
        )
        # The sub-run gets its own ledger reference too so any further
        # delegation it performs (sub-sub-agent) lands in the same
        # store rooted at the same parent ancestry.
        if graph_store is not None:
            sub_metadata[AGENT_GRAPH_STORE_KEY] = graph_store
        sub_ctx = RunContext(
            agent_name=agent.name,
            session_id=parent_ctx.session_id,
            metadata=sub_metadata,
        )

        # Pick up the outer call_id surfaced via the public contextvar
        # if a caller set one. Defaults to None — matches the pre-3B
        # behaviour exactly.
        parent_call_id = outer_call_id()

        # Wave 2: emit SubagentStart on the parent BEFORE the sub-runner
        # begins so even a crashing sub-run leaves an audit trail.
        if sink is not None and getattr(sink, "attached", False):
            start_item = SubagentStartItem(
                agent_name=parent_ctx.agent_name,
                subagent_name=agent.name,
                subagent_session_id=sub_ctx.run_id,
                parent_call_id=parent_call_id,
            )
            await sink.emit(start_item, source="runner")

        # Wave 3C: fire the SUBAGENT_START hook event so registered
        # subscribers (audit, ExecPolicy, metrics, …) can react. The
        # dispatch is best-effort — a failing subscriber must not
        # crash the run that's being recorded.
        try:
            await emit_subagent_start(
                run_id=parent_ctx.run_id,
                agent_name=parent_ctx.agent_name,
                subagent_name=agent.name,
                subagent_session_id=sub_ctx.run_id,
                parent_call_id=parent_call_id,
            )
        except Exception:  # noqa: BLE001 — hooks must not block the run
            _LOG.debug("emit_subagent_start failed", exc_info=True)

        # Wave 3B: upsert OPEN edge into the parent/child ledger. Run
        # *before* the sub-runner so even a crashing sub-run leaves the
        # edge visible (the finally arm flips it to FAILED). All ledger
        # writes are best-effort — a failing store must never crash the
        # sub-run that's being recorded.
        if graph_store is not None:
            try:
                await graph_store.upsert_spawn_edge(
                    parent_thread_id=parent_ctx.run_id,
                    child_thread_id=sub_ctx.run_id,
                    subagent_name=agent.name,
                    status=SpawnEdgeStatus.OPEN,
                    parent_call_id=parent_call_id,
                )
            except Exception:  # noqa: BLE001 — audit must not block the run
                _LOG.debug("agent_graph_store upsert (OPEN) failed", exc_info=True)

        success = True
        cancelled = False
        final_text: str | None = None
        error_text: str | None = None
        try:
            result = await sub_runner(agent, input, ctx=sub_ctx)
        except BaseException as exc:
            success = False
            error_text = f"{type(exc).__name__}: {exc}"[:200]
            # CancelledError must be flagged separately so the ledger can
            # distinguish operator/parent cancellation from a crash.
            from concurrent.futures import CancelledError as _CFCancelledError

            if isinstance(exc, _CFCancelledError) or type(exc).__name__ == "CancelledError":
                cancelled = True
            raise
        finally:
            # Compose the SubagentStop emission AFTER the run returns so
            # we have the final_output to surface. The ``finally`` arm
            # guarantees we emit one Stop even when the sub-run raises.
            if sink is not None and getattr(sink, "attached", False):
                if success and "result" in locals():
                    final_text = (
                        str(result.final_output) if result.final_output is not None else None
                    )
                    if result.error:
                        success = False
                        error_text = str(result.error)[:200]
                stop_item = SubagentStopItem(
                    agent_name=parent_ctx.agent_name,
                    subagent_name=agent.name,
                    subagent_session_id=sub_ctx.run_id,
                    success=success,
                    final_output=final_text,
                )
                await sink.emit(stop_item, source="runner")
            elif success and "result" in locals():
                # Even without a sink we need to compute success/error
                # for the ledger flip below.
                if result.error:
                    success = False
                    error_text = str(result.error)[:200]
                else:
                    final_text = (
                        str(result.final_output) if result.final_output is not None else None
                    )

            # Wave 3C: fire the SUBAGENT_STOP hook event paired with
            # the SUBAGENT_START fired above. Always fires (even when
            # the sink is absent) so audit subscribers see the full
            # spawn/return lifecycle.
            try:
                await emit_subagent_stop(
                    run_id=parent_ctx.run_id,
                    agent_name=parent_ctx.agent_name,
                    subagent_name=agent.name,
                    subagent_session_id=sub_ctx.run_id,
                    success=success,
                    final_output=final_text,
                )
            except Exception:  # noqa: BLE001 — hooks must not block the run
                _LOG.debug("emit_subagent_stop failed", exc_info=True)

            if graph_store is not None:
                if cancelled:
                    final_status = SpawnEdgeStatus.CANCELLED
                elif success:
                    final_status = SpawnEdgeStatus.CLOSED
                else:
                    final_status = SpawnEdgeStatus.FAILED
                meta: dict[str, Any] = {}
                if final_text is not None:
                    meta["final_output_preview"] = final_text[:200]
                if error_text is not None:
                    meta["error"] = error_text
                try:
                    await graph_store.set_spawn_edge_status(
                        child_thread_id=sub_ctx.run_id,
                        status=final_status,
                        metadata=meta,
                    )
                except Exception:  # noqa: BLE001 — audit must not block the run
                    _LOG.debug("agent_graph_store set_status failed", exc_info=True)

        if output_extractor is None:
            return _default_extract(result)
        extracted = output_extractor(result)
        if inspect.isawaitable(extracted):
            extracted = await extracted
        return extracted

    schema = function_schema(_invoke, name_override=sub_name, description_override=sub_description)
    return FunctionTool(
        name=sub_name,
        description=sub_description,
        schema=schema,
        func=_invoke,
        metadata={"agent_as_tool": agent.name},
    )


def _default_extract(result: RunResult) -> Any:
    """Default extractor — surfaces the sub-run's final output (or its error)."""
    if result.error is not None:
        return {"error": result.error, "agent": result.last_agent}
    return result.final_output
