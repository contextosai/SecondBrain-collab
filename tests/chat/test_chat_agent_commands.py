"""Focused chat task, A2A, and agent command integration tests."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from brain.a2a import A2AConsumeResult, A2AMessage
from brain.adapters.mcp.models import MCPCallResult
from brain.cli import app
from brain.tasks import TaskPlanner

from .helpers import decision_trace_store, initialized_settings, runner

pytestmark = pytest.mark.integration


def test_chat_tasks_mutating_commands(monkeypatch, test_env):
    _ = test_env
    settings = initialized_settings()
    graph = TaskPlanner(settings.paths.db_path).plan("summarize local decisions for review")
    calls: list[dict] = []

    def fake_execute_task_graph(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr("brain.cli.tasks._execute_task_graph", fake_execute_task_graph)
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "tasks_mutating_1"],
        input=(
            f"/tasks approve {graph.task_graph_id} --yes\n"
            f"/tasks run {graph.task_graph_id} --yes --approve-plan\n"
            f"/tasks resume {graph.task_graph_id} --yes --dry-run\n"
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "Plan approved" in result.stdout
    assert len(calls) == 2
    assert calls[0]["resume_from_existing"] is False
    assert calls[1]["resume_from_existing"] is True


def test_chat_a2a_mutating_commands(monkeypatch, test_env):
    _ = test_env

    monkeypatch.setattr("brain.chat.repl.A2ABus.publish", lambda self, **kwargs: "a2a_test_1")
    monkeypatch.setattr(
        "brain.chat.repl.A2ABus.consume",
        lambda self, to_agent: A2AConsumeResult(
            message=A2AMessage(
                message_id="a2a_test_1",
                from_agent="agent_a",
                to_agent=to_agent,
                task="delegated task",
                payload={"x": 1},
                attempt=1,
                status="in_progress",
            ),
            reason="ok",
        ),
    )
    monkeypatch.setattr("brain.chat.repl.A2ABus.ack", lambda self, message_id, result: True)
    monkeypatch.setattr("brain.chat.repl.A2ABus.nack", lambda self, message_id, error: True)
    monkeypatch.setattr(
        "brain.chat.repl.AgentRuntime.from_settings",
        classmethod(
            lambda cls, settings, **kwargs: type(
                "Runtime",
                (),
                {
                    "execute_message": lambda self, message_id: __import__(
                        "brain.agent_builder.runtime", fromlist=["ExecutionResult"]
                    ).ExecutionResult(
                        message_id=message_id,
                        task_id=f"task_{message_id}",
                        context_id="ctx_a2a_exec_1",
                        to_agent_id="agent_b",
                        intent="delegated task",
                        status="completed",
                        result={"text": "done"},
                    )
                },
            )()
        ),
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "a2a_mutating_1"],
        input=(
            "/a2a publish agent_a agent_b delegated task --yes\n"
            "/a2a consume agent_b --yes\n"
            "/a2a ack a2a_test_1 --yes\n"
            "/a2a nack a2a_test_1 --error failed --yes\n"
            "/a2a execute a2a_test_1 --yes\n"
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "Published: a2a_test_1" in result.stdout
    assert "Consumed: a2a_test_1" in result.stdout
    assert "Acked: a2a_test_1" in result.stdout
    assert "Nacked: a2a_test_1" in result.stdout
    assert "Executed: a2a_test_1" in result.stdout


def test_chat_a2a_task_and_push_config_commands(monkeypatch, test_env):
    _ = test_env

    monkeypatch.setattr(
        "brain.chat.repl.A2ABus.get_task",
        lambda self, task_id, history_length=None: A2AMessage(
            message_id="a2a_task_1",
            from_agent="agent_a",
            to_agent="agent_b",
            task="task payload",
            payload={"x": 1},
            correlation_id="ctx_chat_1",
            status="pending",
        ).to_task(),
    )
    monkeypatch.setattr(
        "brain.chat.repl.A2ABus.list_tasks",
        lambda self, **kwargs: type(
            "TaskListResponse",
            (),
            {
                "model_dump": lambda _self, **dump_kwargs: {
                    "tasks": [
                        A2AMessage(
                            message_id="a2a_task_1",
                            from_agent="agent_a",
                            to_agent="agent_b",
                            task="task payload",
                            payload={"x": 1},
                            correlation_id="ctx_chat_1",
                            status="pending",
                        )
                        .to_task()
                        .model_dump(by_alias=True, exclude_none=True)
                    ],
                    "nextPageToken": "",
                    "pageSize": 50,
                    "totalSize": 1,
                }
            },
        )(),
    )
    monkeypatch.setattr(
        "brain.chat.repl.A2ABus.cancel_task",
        lambda self, task_id, metadata=None: A2AMessage(
            message_id="a2a_task_1",
            from_agent="agent_a",
            to_agent="agent_b",
            task="task payload",
            payload={"x": 1},
            correlation_id="ctx_chat_1",
            status="canceled",
        ).to_task(),
    )
    monkeypatch.setattr(
        "brain.chat.repl.A2ABus.subscribe_to_task",
        lambda self, task_id: [
            type(
                "StreamEvent",
                (),
                {
                    "model_dump": lambda _self, **dump_kwargs: {
                        "task": A2AMessage(
                            message_id="a2a_task_1",
                            from_agent="agent_a",
                            to_agent="agent_b",
                            task="task payload",
                            payload={"x": 1},
                            correlation_id="ctx_chat_1",
                            status="in_progress",
                        )
                        .to_task()
                        .model_dump(by_alias=True, exclude_none=True)
                    }
                },
            )()
        ],
    )
    monkeypatch.setattr(
        "brain.chat.repl.A2ABus.create_push_notification_config",
        lambda self, **kwargs: type(
            "PushConfig",
            (),
            {
                "model_dump": lambda _self, **dump_kwargs: {
                    "id": "push_1",
                    "taskId": "task_a2a_task_1",
                    "url": "https://client.example.com/a2a/webhook",
                    "createdAt": "2026-01-01T00:00:00+00:00",
                    "updatedAt": "2026-01-01T00:00:00+00:00",
                }
            },
        )(),
    )
    monkeypatch.setattr(
        "brain.chat.repl.A2ABus.get_push_notification_config",
        lambda self, task_id, config_id: type(
            "PushConfig",
            (),
            {
                "model_dump": lambda _self, **dump_kwargs: {
                    "id": config_id,
                    "taskId": task_id,
                    "url": "https://client.example.com/a2a/webhook",
                    "createdAt": "2026-01-01T00:00:00+00:00",
                    "updatedAt": "2026-01-01T00:00:00+00:00",
                }
            },
        )(),
    )
    monkeypatch.setattr(
        "brain.chat.repl.A2ABus.list_push_notification_configs",
        lambda self, task_id, page_size=50, page_token="": type(
            "PushConfigList",
            (),
            {
                "model_dump": lambda _self, **dump_kwargs: {
                    "configs": [
                        {
                            "id": "push_1",
                            "taskId": task_id,
                            "url": "https://client.example.com/a2a/webhook",
                            "createdAt": "2026-01-01T00:00:00+00:00",
                            "updatedAt": "2026-01-01T00:00:00+00:00",
                        }
                    ],
                    "nextPageToken": "",
                    "pageSize": page_size,
                    "totalSize": 1,
                }
            },
        )(),
    )
    monkeypatch.setattr(
        "brain.chat.repl.A2ABus.delete_push_notification_config",
        lambda self, task_id, config_id: True,
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "a2a_task_ops_1"],
        input=(
            "/a2a get-task task_a2a_task_1\n"
            "/a2a list-tasks --status submitted\n"
            "/a2a cancel-task task_a2a_task_1 --yes\n"
            "/a2a subscribe task_a2a_task_1\n"
            "/a2a push-config-create task_a2a_task_1 --url https://client.example.com/a2a/webhook --yes\n"  # noqa: E501
            "/a2a push-config-get task_a2a_task_1 push_1\n"
            "/a2a push-configs task_a2a_task_1\n"
            "/a2a push-config-delete task_a2a_task_1 push_1 --yes\n"
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert '"id": "task_a2a_task_1"' in result.stdout
    assert '"totalSize": 1' in result.stdout
    assert '"id": "push_1"' in result.stdout
    assert "Deleted push config: push_1" in result.stdout


def test_chat_agent_run_wait_executes_inline(monkeypatch, test_env):
    _ = test_env

    monkeypatch.setattr(
        "brain.chat.commands.agent_builder.confirm_mutating_command",
        lambda state, ctx, command_name, force_yes=False: True,
    )

    captured: dict[str, object] = {}

    class _FakeRuntime:
        def send_message(self, to_agent_id, request):
            captured["to_agent_id"] = to_agent_id
            captured["request"] = request
            from brain.agent_builder.runtime import ExecutionResult, SendMessageResult

            return SendMessageResult(
                message_id="a2a_inline_1",
                trace_id="tr_inline_1",
                to_agent_id="agent-inline",
                status="completed",
                task=None,
                execution=ExecutionResult(
                    message_id="a2a_inline_1",
                    task_id="task_a2a_inline_1",
                    context_id="ctx_inline_1",
                    to_agent_id="agent-inline",
                    intent="agent-inline",
                    status="completed",
                    result={"text": "inline done", "blocking": request.configuration.blocking},
                ),
            )

    monkeypatch.setattr(
        "brain.agent_builder.runtime.AgentRuntime.from_settings",
        classmethod(lambda cls, settings, **kwargs: _FakeRuntime()),
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "agent_run_wait_1"],
        input=(
            '/agent run agent-inline --message "Summarize release notes" '
            '--payload-json "{\\"topic\\":\\"release-notes\\"}" '
            "--reference-task-id task_prior_1 --history-length 4 --wait\n/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "Dispatched: a2a_inline_1" in result.stdout
    assert "Exec:" in result.stdout
    assert "inline done" in result.stdout
    assert captured["to_agent_id"] == "agent-inline"
    request = captured["request"]
    assert request.message.context_id == "agent_run_wait_1"
    assert request.message.reference_task_ids == ["task_prior_1"]
    assert request.configuration.history_length == 4
    assert request.configuration.blocking is True
    assert request.message.parts[0].text == "Summarize release notes"
    assert request.message.parts[1].data == {"topic": "release-notes"}


def test_chat_agent_run_forwards_task_id_for_continuation(monkeypatch, test_env):
    _ = test_env

    monkeypatch.setattr(
        "brain.chat.commands.agent_builder.confirm_mutating_command",
        lambda state, ctx, command_name, force_yes=False: True,
    )

    captured: dict[str, object] = {}

    class _FakeRuntime:
        def send_message(self, to_agent_id, request):
            captured["to_agent_id"] = to_agent_id
            captured["request"] = request
            from brain.a2a import A2ATask, A2ATaskStatus
            from brain.agent_builder.runtime import SendMessageResult

            return SendMessageResult(
                message_id="a2a_continue_1",
                trace_id="tr_continue_1",
                to_agent_id="agent-inline",
                status="submitted",
                task=A2ATask(
                    id=request.message.task_id or "task_missing",
                    contextId="ctx_prior_1",
                    status=A2ATaskStatus(state="TASK_STATE_SUBMITTED"),
                    history=[request.message],
                ),
            )

    monkeypatch.setattr(
        "brain.agent_builder.runtime.AgentRuntime.from_settings",
        classmethod(lambda cls, settings, **kwargs: _FakeRuntime()),
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "agent_run_continue_1"],
        input=(
            '/agent run agent-inline --task-id task_prior_42 --message "Add customer impact" '
            '--payload-json "{\\"audience\\":\\"customers\\"}"\n/exit\n'
        ),
    )
    assert result.exit_code == 0
    assert "Dispatched: a2a_continue_1" in result.stdout
    assert "Task:" in result.stdout
    assert captured["to_agent_id"] == "agent-inline"
    request = captured["request"]
    assert request.message.task_id == "task_prior_42"
    assert request.message.context_id is None
    assert request.message.parts[0].text == "Add customer impact"
    assert request.message.parts[1].data == {"audience": "customers"}


def test_chat_mcp_call_and_traces_replay(monkeypatch, test_env):
    _ = test_env
    trace_id = decision_trace_store().record(
        request_id="req_test_1",
        task_graph_id="tg_test_1",
        goal="demo replay",
        status="completed",
        started_at=datetime.now(timezone.utc).isoformat(),
        ended_at=datetime.now(timezone.utc).isoformat(),
        latency_ms=5,
        step_results=[{"step_id": "s1"}],
    )

    class FakeHost:
        protocol_version = "2025-11-25"

        def list_servers(self):
            return []

        def call_tool(self, *, server, tool_name, arguments):
            _ = (server, tool_name, arguments)
            return MCPCallResult(ok=True, output={"ok": True, "pong": "yes"})

    monkeypatch.setattr("brain.chat.repl.MCPHost.from_configs", lambda **kwargs: FakeHost())
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "mcp_trace_1"],
        input=(
            '/mcp call demo ping --args-json "{\\"k\\":\\"v\\"}"\n'
            f"/traces replay {trace_id}\n"
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "MCP call succeeded." in result.stdout
    assert "Replay trace:" in result.stdout
