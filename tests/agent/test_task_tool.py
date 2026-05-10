"""Tests for brain.agent.task_tool — model-callable task delegation."""

from __future__ import annotations

from dataclasses import replace

import pytest

from brain.agent.task_tool import (
    DEFAULT_MAX_DEPTH,
    TASK_TOOL_ID,
    TaskDelegationError,
    TaskDelegator,
    TaskExecutor,
    TaskRequest,
    TaskResult,
    register_task_tool,
)
from brain.kernel.events import EventBus, TaskReturned, TaskSpawned
from brain.kernel.tooling.registry import ToolRegistry
from brain.runtime.session_env import InMemorySessionEnv


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _FakeExecutor:
    """Records calls and returns scripted results."""

    def __init__(self, *, success: bool = True, output: str = "ok", raises: bool = False):
        self.calls: list = []
        self._success = success
        self._output = output
        self._raises = raises

    def execute(self, request: TaskRequest, *, env):
        self.calls.append({"request": request, "env": env})
        if self._raises:
            raise RuntimeError("boom")
        return TaskResult(
            run_id="will-be-overridden",
            parent_run_id=request.parent_run_id,
            agent_type=request.agent_type,
            success=self._success,
            output=self._output,
            duration_ms=10,
        )


# ---------------------------------------------------------------------------
# Envelope dataclasses
# ---------------------------------------------------------------------------


def test_task_request_defaults() -> None:
    req = TaskRequest(intent="research X")
    assert req.agent_type == "default"
    assert req.depth == 0
    assert req.max_steps == 6
    assert req.metadata == {}


def test_task_result_to_dict_round_trip() -> None:
    result = TaskResult(
        run_id="r1",
        parent_run_id="p1",
        agent_type="default",
        success=True,
        output="done",
        duration_ms=42,
        metadata={"k": "v"},
    )
    d = result.to_dict()
    assert d["run_id"] == "r1"
    assert d["success"] is True
    assert d["metadata"] == {"k": "v"}


def test_executor_satisfies_protocol() -> None:
    assert isinstance(_FakeExecutor(), TaskExecutor)


# ---------------------------------------------------------------------------
# TaskDelegator
# ---------------------------------------------------------------------------


def test_delegate_calls_executor_and_stamps_run_id() -> None:
    executor = _FakeExecutor(output="hello")
    delegator = TaskDelegator(executor)
    result = delegator.delegate(TaskRequest(intent="research"))
    assert result.success is True
    assert result.output == "hello"
    assert result.run_id.startswith("task_")
    assert result.run_id != "will-be-overridden"
    assert len(executor.calls) == 1


def test_delegate_emits_spawned_and_returned_events() -> None:
    bus = EventBus()
    received: list = []
    bus.subscribe(received.append, event_types=[TaskSpawned, TaskReturned])

    executor = _FakeExecutor()
    delegator = TaskDelegator(executor, event_bus=bus)
    delegator.delegate(TaskRequest(intent="task-A", parent_run_id="p1"))

    assert [type(e).__name__ for e in received] == ["TaskSpawned", "TaskReturned"]
    spawned, returned = received
    assert spawned.parent_run_id == "p1"
    assert spawned.depth == 1
    assert spawned.intent == "task-A"
    assert returned.success is True
    assert returned.child_run_id == spawned.child_run_id


def test_delegate_depth_increments_in_event() -> None:
    bus = EventBus()
    seen: list = []
    bus.subscribe(seen.append, event_types=[TaskSpawned])
    delegator = TaskDelegator(_FakeExecutor(), event_bus=bus)
    delegator.delegate(TaskRequest(intent="t", depth=2))
    assert seen[0].depth == 3


def test_delegate_refuses_when_depth_at_limit() -> None:
    delegator = TaskDelegator(_FakeExecutor(), max_depth=3)
    with pytest.raises(TaskDelegationError):
        delegator.delegate(TaskRequest(intent="too-deep", depth=3))


def test_delegate_default_max_depth() -> None:
    delegator = TaskDelegator(_FakeExecutor())
    assert delegator.max_depth == DEFAULT_MAX_DEPTH


def test_delegate_max_depth_must_be_positive() -> None:
    with pytest.raises(ValueError):
        TaskDelegator(_FakeExecutor(), max_depth=0)


def test_delegate_passes_scoped_env_to_executor() -> None:
    parent_env = InMemorySessionEnv()
    parent_env.write_file("notes.md", "parent")
    executor = _FakeExecutor()
    delegator = TaskDelegator(executor, env=parent_env)
    delegator.delegate(TaskRequest(intent="t"))
    child_env = executor.calls[0]["env"]
    assert child_env is not None
    # Child can write into its scoped area, parent observes via the namespace path.
    child_env.write_file("artifact.txt", "child-data")
    listing = parent_env.listdir("tasks")
    assert listing  # at least one child run dir created


def test_delegate_scoped_env_uses_explicit_subpath() -> None:
    parent_env = InMemorySessionEnv()
    executor = _FakeExecutor()
    delegator = TaskDelegator(executor, env=parent_env)
    delegator.delegate(TaskRequest(intent="t", env_subpath="research/alpha"))
    executor.calls[0]["env"].write_file("note.md", "x")
    assert parent_env.read_file("tasks/research/alpha/note.md") == "x"


def test_delegate_no_env_when_no_parent_env() -> None:
    executor = _FakeExecutor()
    delegator = TaskDelegator(executor)
    delegator.delegate(TaskRequest(intent="t"))
    assert executor.calls[0]["env"] is None


def test_delegate_converts_executor_exception_to_failed_result() -> None:
    bus = EventBus()
    received: list = []
    bus.subscribe(received.append, event_types=[TaskSpawned, TaskReturned])
    delegator = TaskDelegator(_FakeExecutor(raises=True), event_bus=bus)
    result = delegator.delegate(TaskRequest(intent="t"))
    assert result.success is False
    assert "RuntimeError" in (result.error or "")
    # Both events still emitted.
    assert len(received) == 2
    assert received[1].success is False


def test_delegate_executor_run_id_overridden() -> None:
    """Even if executor returns a run_id, delegator stamps the canonical one."""
    delegator = TaskDelegator(_FakeExecutor())
    result = delegator.delegate(TaskRequest(intent="t"))
    assert result.run_id != "will-be-overridden"


def test_delegate_preserves_executor_duration_when_set() -> None:
    class FixedDurationExec:
        def execute(self, request, *, env):
            return TaskResult(
                run_id="x",
                parent_run_id=request.parent_run_id,
                agent_type=request.agent_type,
                success=True,
                duration_ms=999,
            )

    delegator = TaskDelegator(FixedDurationExec())
    result = delegator.delegate(TaskRequest(intent="t"))
    assert result.duration_ms == 999


# ---------------------------------------------------------------------------
# Tool registration
# ---------------------------------------------------------------------------


def test_register_task_tool_adds_spec_and_callable() -> None:
    registry = ToolRegistry()
    delegator = TaskDelegator(_FakeExecutor())
    register_task_tool(registry, delegator=delegator)
    spec = registry.get(TASK_TOOL_ID)
    assert spec is not None
    assert spec.tool_id == "task"
    callable_fn = registry.get_callable(TASK_TOOL_ID)
    assert callable_fn is not None


def test_registered_callable_invokes_delegator() -> None:
    registry = ToolRegistry()
    executor = _FakeExecutor(output="child-output")
    delegator = TaskDelegator(executor)
    register_task_tool(registry, delegator=delegator)
    fn = registry.get_callable(TASK_TOOL_ID)
    assert fn is not None
    result = fn(intent="research", agent_type="researcher")
    assert result["success"] is True
    assert result["output"] == "child-output"
    assert result["agent_type"] == "researcher"
    assert executor.calls[0]["request"].agent_type == "researcher"


def test_registered_callable_returns_failed_result_on_depth_limit() -> None:
    registry = ToolRegistry()
    delegator = TaskDelegator(_FakeExecutor(), max_depth=2)
    register_task_tool(registry, delegator=delegator)
    fn = registry.get_callable(TASK_TOOL_ID)
    assert fn is not None
    result = fn(intent="too-deep", depth=2)
    assert result["success"] is False
    assert result["metadata"]["reason"] == "depth_exceeded"
    assert "depth" in (result["error"] or "")


def test_registered_callable_threads_parent_run_id_and_depth() -> None:
    registry = ToolRegistry()
    bus = EventBus()
    seen: list = []
    bus.subscribe(seen.append, event_types=[TaskSpawned])
    delegator = TaskDelegator(_FakeExecutor(), event_bus=bus)
    register_task_tool(registry, delegator=delegator)
    fn = registry.get_callable(TASK_TOOL_ID)
    fn(intent="x", parent_run_id="parent-A", depth=1)
    assert seen[0].parent_run_id == "parent-A"
    assert seen[0].depth == 2  # parent depth 1 + 1


def test_register_is_idempotent_replaces_callable() -> None:
    registry = ToolRegistry()
    e1 = _FakeExecutor(output="first")
    e2 = _FakeExecutor(output="second")
    register_task_tool(registry, delegator=TaskDelegator(e1))
    register_task_tool(registry, delegator=TaskDelegator(e2))
    fn = registry.get_callable(TASK_TOOL_ID)
    out = fn(intent="x")
    assert out["output"] == "second"
    assert e1.calls == []
    assert len(e2.calls) == 1


def test_registered_callable_ignores_unknown_kwargs() -> None:
    registry = ToolRegistry()
    register_task_tool(registry, delegator=TaskDelegator(_FakeExecutor()))
    fn = registry.get_callable(TASK_TOOL_ID)
    # Framework may pass extra kwargs we don't model — should not raise.
    out = fn(intent="x", tool_call_id="abc-123", trace_id="t1")
    assert out["success"] is True


def test_request_replace_dataclass() -> None:
    """Sanity: TaskRequest is a frozen dataclass and supports dataclasses.replace."""
    req = TaskRequest(intent="x")
    req2 = replace(req, depth=1)
    assert req.depth == 0
    assert req2.depth == 1
