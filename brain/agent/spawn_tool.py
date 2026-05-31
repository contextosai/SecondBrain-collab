"""Spawn-subagent tool registration.

Lives at the agent layer (not kernel) because constructing a child harness
requires the full agent + provider + factory wiring. The kernel exposes
:class:`brain.kernel.tooling.registry.ToolRegistry` and this module
registers the ``agent.spawn`` tool into it on demand.

Call :func:`register_spawn_tool` from the application bootstrap (CLI startup
or any other entry point) once the default registry is available.
"""

from __future__ import annotations

from typing import Any, Callable

from brain.kernel.contracts import SafetyClass, ToolArgSchema, ToolSpec
from brain.kernel.tooling.registry import ToolRegistry

SPAWN_TOOL_ID = "agent.spawn"


def _make_spawn_fn() -> Callable[..., Any]:
    """Return a callable that spawns a child :class:`AgentHarness` run."""

    def spawn_subagent(
        task: str,
        agent_type: str = "default",
        think_level: str = "off",
        max_steps: int = 6,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        try:
            from brain.agent.harness import AgentHarness
            from brain.agent.subagent import SubAgentConfig, SubAgentRegistry
            from brain.agent.tools import AgentToolRegistry
            from brain.config import get_settings
            from brain.providers.router import ModelRouter
            from brain.runtime.service_factory import (
                get_event_log,
                get_file_hash_store,
                get_retriever,
                get_vector_store,
            )

            settings = get_settings()
            provider = ModelRouter()
            event_log = get_event_log()
            tools = AgentToolRegistry(
                settings=settings,
                retriever=get_retriever(),
                event_log=event_log,
                vector_store=get_vector_store(),
                file_hash_store=get_file_hash_store(),
            )

            from brain.agent.governance import subagent_gate

            def harness_factory(cfg: SubAgentConfig) -> AgentHarness:
                return AgentHarness(
                    provider=provider,
                    tools=tools,
                    event_log=event_log,
                    max_steps=min(int(cfg.max_steps), 6),
                    think_level=cfg.think_level,
                    trace_state_dir=settings.paths.state_dir,
                    trace_surface="spawn_tool_subagent",
                    trace_runner_kind="agentic",
                    governance=subagent_gate(settings, "subagent"),
                )

            registry_inst = SubAgentRegistry(max_concurrent=3)
            config = SubAgentConfig(
                name=f"subagent_{agent_type}",
                task=task,
                agent_type=agent_type,
                think_level=think_level,
                max_steps=min(int(max_steps), 6),
            )
            handle = registry_inst.spawn(config, harness_factory)
            result = handle.get_result(timeout=240)
            return {
                "agent_id": result.agent_id,
                "status": result.status.value,
                "output": result.output or "",
                "normalized_result": result.normalized_result,
                "error": result.error,
                "duration_ms": result.duration_ms,
            }
        except Exception as exc:
            return {"error": str(exc), "status": "failed", "output": ""}

    return spawn_subagent


def _spawn_tool_spec() -> ToolSpec:
    return ToolSpec(
        tool_id=SPAWN_TOOL_ID,
        name="Spawn Sub-agent",
        description=(
            "Spawn a focused child agent to execute a distinct sub-task. "
            "The child gets its own tool budget and recursion depth limit. "
            "Use for parallelisable or deeply nested tasks. "
            "Returns the child agent's text output plus a normalized findings envelope."
        ),
        safety_class=SafetyClass.LOCAL_WRITE,
        idempotent=False,
        args_schema=[
            ToolArgSchema(
                name="task",
                type="string",
                required=True,
                description="Full description of what the child agent should accomplish.",
            ),
            ToolArgSchema(
                name="agent_type",
                type="string",
                required=False,
                description="Specialised agent type (default: 'default').",
                default="default",
            ),
            ToolArgSchema(
                name="think_level",
                type="string",
                required=False,
                description="Thinking depth: off | low | medium | high.",
                default="off",
            ),
            ToolArgSchema(
                name="max_steps",
                type="integer",
                required=False,
                description="Maximum tool calls for child agent (capped at 6).",
                default=6,
            ),
        ],
        allowlisted_agents=["*"],
        emit_trace=True,
    )


def register_spawn_tool(registry: ToolRegistry) -> None:
    """Register the ``agent.spawn`` tool into *registry*.

    Idempotent: calling more than once just overwrites the existing entry.
    """
    registry.register(_spawn_tool_spec(), fn=_make_spawn_fn())
