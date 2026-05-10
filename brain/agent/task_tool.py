"""Model-callable ``task`` tool for sub-agent delegation.

This sits one notch above the existing ``agent.spawn`` tool: it provides a
clean, testable framework primitive (request/result envelopes, depth
tracking, event-bus integration, optional :class:`SessionEnv` scoping) that
the LLM can invoke directly to delegate a focused sub-task to a child
agent. The actual child-agent implementation is pluggable via the
:class:`TaskExecutor` Protocol so tests and alternate runtimes can swap it.

Why a separate module from ``agent.spawn``?

* ``agent.spawn`` is tightly coupled to ``AgentHarness`` + service factory
  for the production path. It's the right tool when you want the full
  battle-tested wiring.
* ``task`` here is the *framework primitive*: minimal dependencies,
  injectable executor, explicit depth + event semantics. Useful for new
  agents, tests, sandboxes, and richer orchestration patterns where the
  caller wants to control event observability.

Both can coexist in the same registry with different ``tool_id`` values
(``agent.spawn`` and ``task`` respectively).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol, runtime_checkable
from uuid import uuid4

from brain.kernel.contracts import SafetyClass, ToolArgSchema, ToolSpec
from brain.kernel.events import EventBus, TaskReturned, TaskSpawned
from brain.kernel.tooling.registry import ToolRegistry
from brain.runtime.session_env import SessionEnv


__all__ = [
    "TASK_TOOL_ID",
    "TaskDelegationError",
    "TaskDelegator",
    "TaskExecutor",
    "TaskRequest",
    "TaskResult",
    "register_task_tool",
]


TASK_TOOL_ID = "task"

DEFAULT_MAX_DEPTH = 4


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class TaskDelegationError(RuntimeError):
    """Raised when delegation cannot proceed (e.g. depth limit exceeded)."""


# ---------------------------------------------------------------------------
# Request / Result envelopes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TaskRequest:
    """Description of a sub-task to delegate to a child agent."""

    intent: str
    agent_type: str = "default"
    parent_run_id: str = ""
    depth: int = 0
    max_steps: int = 6
    think_level: str = "off"
    env_subpath: str = ""  # optional: scope child env to a subpath
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TaskResult:
    """Outcome of a delegated child run."""

    run_id: str
    parent_run_id: str
    agent_type: str
    success: bool
    output: str = ""
    error: str | None = None
    duration_ms: int = 0
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "parent_run_id": self.parent_run_id,
            "agent_type": self.agent_type,
            "success": self.success,
            "output": self.output,
            "error": self.error,
            "duration_ms": self.duration_ms,
            "metadata": dict(self.metadata),
        }


# ---------------------------------------------------------------------------
# Executor Protocol
# ---------------------------------------------------------------------------


@runtime_checkable
class TaskExecutor(Protocol):
    """Pluggable strategy that runs the child agent for a :class:`TaskRequest`.

    The Protocol is intentionally narrow: implementations decide how to
    construct the child harness, which provider/tools to wire, and how to
    enforce step / time budgets. The :class:`TaskDelegator` handles depth,
    env scoping, and event emission outside this contract.
    """

    def execute(
        self,
        request: TaskRequest,
        *,
        env: SessionEnv | None,
    ) -> TaskResult: ...


# ---------------------------------------------------------------------------
# Delegator
# ---------------------------------------------------------------------------


class TaskDelegator:
    """Orchestrates a single round of sub-task delegation.

    Responsibilities:

    * enforce ``max_depth`` (default 4) — refuses to spawn beyond that
    * scope a :class:`SessionEnv` for the child if one is configured
    * emit :class:`TaskSpawned` / :class:`TaskReturned` on the event bus
    * mint a child ``run_id`` and stamp it onto the result

    The actual agent execution is delegated to the :class:`TaskExecutor`.
    """

    def __init__(
        self,
        executor: TaskExecutor,
        *,
        max_depth: int = DEFAULT_MAX_DEPTH,
        env: SessionEnv | None = None,
        event_bus: EventBus | None = None,
        env_namespace: str = "tasks",
    ) -> None:
        if max_depth < 1:
            raise ValueError("max_depth must be >= 1")
        self._executor = executor
        self._max_depth = max_depth
        self._env = env
        self._event_bus = event_bus
        self._env_namespace = env_namespace

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def max_depth(self) -> int:
        return self._max_depth

    # ------------------------------------------------------------------
    # Delegation
    # ------------------------------------------------------------------

    def delegate(self, request: TaskRequest) -> TaskResult:
        """Run *request* via the executor, enforcing depth + env policy."""
        if request.depth >= self._max_depth:
            raise TaskDelegationError(
                f"task delegation depth {request.depth} exceeds max_depth={self._max_depth}"
            )
        child_run_id = f"task_{uuid4().hex[:12]}"
        child_env = self._scope_env(child_run_id, request.env_subpath)
        if self._event_bus is not None:
            self._event_bus.emit(
                TaskSpawned(
                    run_id=child_run_id,
                    parent_run_id=request.parent_run_id,
                    child_run_id=child_run_id,
                    child_agent=request.agent_type,
                    intent=request.intent,
                    depth=request.depth + 1,
                )
            )
        started_ms = int(time.time() * 1000)
        try:
            result = self._executor.execute(request, env=child_env)
            stamped = self._stamp_result(result, child_run_id, request, started_ms)
        except Exception as exc:  # noqa: BLE001 — convert to typed result
            duration = max(0, int(time.time() * 1000) - started_ms)
            stamped = TaskResult(
                run_id=child_run_id,
                parent_run_id=request.parent_run_id,
                agent_type=request.agent_type,
                success=False,
                output="",
                error=f"{type(exc).__name__}: {exc}",
                duration_ms=duration,
            )
        if self._event_bus is not None:
            self._event_bus.emit(
                TaskReturned(
                    run_id=child_run_id,
                    parent_run_id=request.parent_run_id,
                    child_run_id=child_run_id,
                    child_agent=request.agent_type,
                    success=stamped.success,
                    duration_ms=stamped.duration_ms,
                )
            )
        return stamped

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _scope_env(self, child_run_id: str, requested_subpath: str) -> SessionEnv | None:
        if self._env is None:
            return None
        subpath = (requested_subpath or "").strip().strip("/")
        scope_target = (
            f"{self._env_namespace}/{child_run_id}"
            if not subpath
            else f"{self._env_namespace}/{subpath}"
        )
        return self._env.scope(scope_target)

    def _stamp_result(
        self,
        result: TaskResult,
        child_run_id: str,
        request: TaskRequest,
        started_ms: int,
    ) -> TaskResult:
        # Executors may return their own run_id; we override with the one we emitted
        # in TaskSpawned so downstream observers see consistent IDs.
        duration = result.duration_ms or max(0, int(time.time() * 1000) - started_ms)
        return TaskResult(
            run_id=child_run_id,
            parent_run_id=request.parent_run_id,
            agent_type=request.agent_type,
            success=result.success,
            output=result.output,
            error=result.error,
            duration_ms=duration,
            metadata=dict(result.metadata),
        )


# ---------------------------------------------------------------------------
# ToolSpec + registration
# ---------------------------------------------------------------------------


def _task_tool_spec() -> ToolSpec:
    return ToolSpec(
        tool_id=TASK_TOOL_ID,
        name="Delegate Task",
        description=(
            "Delegate a focused sub-task to a child agent with bounded depth, "
            "isolated working area, and observable lifecycle events. Use for "
            "parallel research, isolated exploration, or distinct sub-problems "
            "that would clutter the current run's context. Returns the child's "
            "output and a typed result envelope."
        ),
        safety_class=SafetyClass.LOCAL_WRITE,
        idempotent=False,
        args_schema=[
            ToolArgSchema(
                name="intent",
                type="string",
                required=True,
                description="What the child agent should accomplish.",
            ),
            ToolArgSchema(
                name="agent_type",
                type="string",
                required=False,
                description="Specialised child agent profile (default: 'default').",
                default="default",
            ),
            ToolArgSchema(
                name="max_steps",
                type="integer",
                required=False,
                description="Step budget for the child agent (capped by executor policy).",
                default=6,
            ),
            ToolArgSchema(
                name="think_level",
                type="string",
                required=False,
                description="Thinking depth for the child: off | low | medium | high.",
                default="off",
            ),
            ToolArgSchema(
                name="env_subpath",
                type="string",
                required=False,
                description=(
                    "Optional subpath under the parent's session env to scope "
                    "the child's working area (e.g. 'research/topic-a')."
                ),
                default="",
            ),
        ],
        allowlisted_agents=["*"],
        emit_trace=True,
    )


def _make_task_callable(delegator: TaskDelegator) -> Any:
    """Build the callable registered into :class:`ToolRegistry`.

    The callable accepts the tool args plus framework-passed kwargs
    (``parent_run_id``, ``depth``) so callers can thread depth correctly
    when nesting; missing values default to safe values.
    """

    def run_task(
        intent: str,
        agent_type: str = "default",
        max_steps: int = 6,
        think_level: str = "off",
        env_subpath: str = "",
        *,
        parent_run_id: str = "",
        depth: int = 0,
        metadata: Mapping[str, Any] | None = None,
        **_extra: Any,
    ) -> dict[str, Any]:
        request = TaskRequest(
            intent=intent,
            agent_type=agent_type or "default",
            parent_run_id=parent_run_id,
            depth=int(depth or 0),
            max_steps=int(max_steps or 6),
            think_level=think_level or "off",
            env_subpath=env_subpath or "",
            metadata=dict(metadata or {}),
        )
        try:
            result = delegator.delegate(request)
            return result.to_dict()
        except TaskDelegationError as exc:
            return {
                "run_id": "",
                "parent_run_id": parent_run_id,
                "agent_type": agent_type or "default",
                "success": False,
                "output": "",
                "error": str(exc),
                "duration_ms": 0,
                "metadata": {"reason": "depth_exceeded"},
            }

    return run_task


def register_task_tool(
    registry: ToolRegistry,
    *,
    delegator: TaskDelegator,
) -> None:
    """Register the model-callable ``task`` tool backed by *delegator*.

    Idempotent: re-registering with a new delegator replaces the binding.
    """
    registry.register(_task_tool_spec(), fn=_make_task_callable(delegator))
