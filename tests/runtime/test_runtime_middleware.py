from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from brain.agent.artifact_store import ArtifactStore
from brain.agent.tool_executor_v2 import BoundedToolExecutor
from brain.agent.tool_outcomes import ToolDenied, ToolExecutionResult, ToolFailure
from brain.agent.turn_budget import TurnBudget
from brain.agent.turn_state import TurnRuntimeState
from brain.config import get_settings
from brain.providers.base import ToolCall
from brain.state import EventLog, run_migrations
from brain.workflows import WorkflowRunner
from brain.workflows.spec import parse_workflow_payload


class _ToolResult:
    def __init__(self, *, status: str, payload: dict, error: str | None = None) -> None:
        self.status = status
        self._payload = payload
        self.error = error
        self.artifacts = []
        self.citations = []
        self.risk_tags = []
        self.telemetry = {}

    def to_legacy_dict(self) -> dict:
        return dict(self._payload)


class _FakeTools:
    permission_mode = SimpleNamespace(value="normal")

    def __init__(self, result: _ToolResult) -> None:
        self.result = result
        self.calls: list[tuple[str, dict]] = []

    def run_with_context(self, name, arguments, *, run_context, confirm_write=False):  # noqa: ANN001
        _ = (run_context, confirm_write)
        self.calls.append((name, arguments))
        return self.result


class _RecordingMiddleware:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, str]] = []

    def before_tool_call(self, context) -> None:  # noqa: ANN001
        self.events.append(("before_tool", context.tool_name, context.trace_id))

    def after_tool_call(self, context, outcome) -> None:  # noqa: ANN001
        self.events.append(("after_tool", context.tool_name, type(outcome).__name__))

    def on_tool_error(self, context, error: str) -> None:  # noqa: ANN001
        self.events.append(("tool_error", context.tool_name, error))

    def before_workflow_step(self, context) -> None:  # noqa: ANN001
        self.events.append(("before_step", context.step_id, context.step_type))

    def after_workflow_step(self, context, result: dict) -> None:  # noqa: ANN001
        self.events.append(("after_step", context.step_id, str(result.get("status"))))


class _FailingMiddleware:
    def before_tool_call(self, context) -> None:  # noqa: ANN001
        _ = context
        raise RuntimeError("hook failed")

    def before_workflow_step(self, context) -> None:  # noqa: ANN001
        _ = context
        raise RuntimeError("workflow hook failed")


def _executor(
    *,
    tools: _FakeTools,
    tmp_path: Path,
    middleware: list[object] | None = None,
    callbacks: MagicMock | None = None,
) -> BoundedToolExecutor:
    return BoundedToolExecutor(
        tools_registry=tools,
        callbacks=callbacks or MagicMock(),
        event_log=MagicMock(),
        checkpoint_store=None,
        artifact_store=ArtifactStore(base_dir=tmp_path / "artifacts"),
        thinking_manager=MagicMock(),
        middleware=middleware,
    )


def _state() -> TurnRuntimeState:
    return TurnRuntimeState(session_id="mw-session", budget=TurnBudget.create(timeout_s=30))


def test_tool_middleware_observes_successful_tool_call(tmp_path: Path) -> None:
    middleware = _RecordingMiddleware()
    tools = _FakeTools(_ToolResult(status="ok", payload={"answer": "42"}))

    outcome = _executor(tools=tools, tmp_path=tmp_path, middleware=[middleware]).execute(
        ToolCall(id="call-1", name="demo_tool", arguments={"q": "life"}),
        _state(),
        web_mode="on",
        budget=TurnBudget.create(timeout_s=30),
        tool_timeout_cap_s=10,
    )

    assert isinstance(outcome, ToolExecutionResult)
    assert middleware.events == [
        ("before_tool", "demo_tool", "mw-session:call-1"),
        ("after_tool", "demo_tool", "ToolExecutionResult"),
    ]


def test_tool_middleware_observes_tool_errors(tmp_path: Path) -> None:
    middleware = _RecordingMiddleware()
    tools = _FakeTools(_ToolResult(status="error", payload={"error": "boom"}, error="boom"))

    outcome = _executor(tools=tools, tmp_path=tmp_path, middleware=[middleware]).execute(
        ToolCall(id="call-2", name="demo_tool", arguments={}),
        _state(),
        web_mode="on",
        budget=TurnBudget.create(timeout_s=30),
        tool_timeout_cap_s=10,
    )

    assert isinstance(outcome, ToolFailure)
    assert middleware.events == [
        ("before_tool", "demo_tool", "mw-session:call-2"),
        ("tool_error", "demo_tool", "boom"),
        ("after_tool", "demo_tool", "ToolFailure"),
    ]


def test_tool_middleware_observes_declined_write_confirmation(tmp_path: Path) -> None:
    middleware = _RecordingMiddleware()
    callbacks = MagicMock()
    callbacks.on_write_confirm.return_value = False
    tools = _FakeTools(
        _ToolResult(
            status="error",
            payload={"error": "Write confirmation required"},
            error="Write confirmation required",
        )
    )

    outcome = _executor(
        tools=tools,
        tmp_path=tmp_path,
        middleware=[middleware],
        callbacks=callbacks,
    ).execute(
        ToolCall(id="call-4", name="write_file", arguments={"path": "note.md", "content": "x"}),
        _state(),
        web_mode="on",
        budget=TurnBudget.create(timeout_s=30),
        tool_timeout_cap_s=10,
    )

    assert isinstance(outcome, ToolDenied)
    assert middleware.events == [
        ("before_tool", "write_file", "mw-session:call-4"),
        ("after_tool", "write_file", "ToolDenied"),
    ]


def test_tool_middleware_failure_does_not_replace_tool_outcome(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    tools = _FakeTools(_ToolResult(status="ok", payload={"answer": "42"}))
    caplog.set_level("WARNING", logger="brain.runtime.middleware")

    outcome = _executor(tools=tools, tmp_path=tmp_path, middleware=[_FailingMiddleware()]).execute(
        ToolCall(id="call-3", name="demo_tool", arguments={}),
        _state(),
        web_mode="on",
        budget=TurnBudget.create(timeout_s=30),
        tool_timeout_cap_s=10,
    )

    assert isinstance(outcome, ToolExecutionResult)
    assert "Runtime middleware hook failed" in caplog.text


def test_workflow_middleware_observes_steps(test_env) -> None:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    middleware = _RecordingMiddleware()
    workflow = parse_workflow_payload(
        {
            "id": "middleware_workflow",
            "version": "1.0.0",
            "title": "Middleware Workflow",
            "steps": [
                {"id": "summary", "type": "synthesize", "template": "done"},
                {
                    "id": "check",
                    "type": "verify",
                    "template": {"checks": ["rowcount>=0"]},
                },
            ],
        }
    )
    runner = WorkflowRunner(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        tools=_FakeTools(_ToolResult(status="ok", payload={})),
        context_retriever=object(),
        db_path=settings.paths.db_path,
        middleware=[middleware],
    )

    summary = runner.run(workflow=workflow, session_id="wf-session")

    assert summary["status"] == "completed"
    assert middleware.events == [
        ("before_step", "summary", "synthesize"),
        ("after_step", "summary", "ok"),
        ("before_step", "check", "verify"),
        ("after_step", "check", "ok"),
    ]


def test_workflow_middleware_failure_does_not_fail_step(
    test_env,
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    caplog.set_level("WARNING", logger="brain.runtime.middleware")
    workflow = parse_workflow_payload(
        {
            "id": "middleware_failure_workflow",
            "version": "1.0.0",
            "title": "Middleware Failure Workflow",
            "steps": [{"id": "summary", "type": "synthesize", "template": "done"}],
        }
    )
    runner = WorkflowRunner(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        tools=_FakeTools(_ToolResult(status="ok", payload={})),
        context_retriever=object(),
        db_path=settings.paths.db_path,
        middleware=[_FailingMiddleware()],
    )

    summary = runner.run(workflow=workflow, session_id="wf-session")

    assert summary["status"] == "completed"
    assert "Runtime middleware hook failed" in caplog.text
