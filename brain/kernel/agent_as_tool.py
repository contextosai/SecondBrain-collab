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

import inspect
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.function_schema import function_schema
from brain.kernel.run_context import RunContext
from brain.kernel.run_result import RunResult
from brain.kernel.tool import FunctionTool

__all__ = [
    "OutputExtractor",
    "SubRunFn",
    "agent_as_tool",
    "default_sub_runner",
]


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
        # its own budget so the sub-run is sandboxed.
        sub_ctx = RunContext(
            agent_name=agent.name,
            session_id=parent_ctx.session_id,
            metadata={
                **parent_ctx.metadata,
                "parent_run_id": parent_ctx.run_id,
                "parent_trace_id": parent_ctx.trace_id,
            },
        )
        result = await sub_runner(agent, input, ctx=sub_ctx)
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
