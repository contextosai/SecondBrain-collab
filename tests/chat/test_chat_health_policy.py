from __future__ import annotations

import io
from types import SimpleNamespace

from rich.console import Console

from brain.agent_runtime.policy import PermissionPolicy
from brain.chat.commands.health import HealthCommand
from brain.chat.cost_tracker import SessionCostTracker
from brain.chat.health_policy import ChatHealthMonitor, ChatHealthPolicy
from brain.chat.repl import _HealthPolicyCallback
from brain.chat.session_store import SessionStore
from brain.chat.turn_journal import TurnJournal
from brain.cli._factory import _ensure_initialized
from brain.state import EventLog


def _state(*, cost_tracker: SessionCostTracker | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        history=[],
        cost_tracker=cost_tracker,
        health_label="",
    )


def _services(session_id: str):
    settings = _ensure_initialized()
    event_log = EventLog(settings.paths.db_path)
    event_log.log_chat_session(
        session_id=session_id,
        provider="local",
        model="local-echo",
        web_mode="off",
    )
    session_store = SessionStore(event_log)
    approval_policy = PermissionPolicy(settings.paths.db_path, approval_mode="safe")
    journal = TurnJournal(event_log)
    transport = SimpleNamespace(journal=journal)
    return settings, session_store, approval_policy, transport


def test_chat_health_policy_auto_pauses_on_token_budget(test_env) -> None:
    _ = test_env
    session_id = "chat_health_pause"
    settings, session_store, approval_policy, transport = _services(session_id)
    tracker = SessionCostTracker()
    tracker.record_turn(9, 4, "gpt-4o-mini")
    state = _state(cost_tracker=tracker)
    monitor = ChatHealthMonitor(
        policy=ChatHealthPolicy(action="pause", max_total_tokens=10),
        session_store=session_store,
        approval_policy=approval_policy,
        context_max_tokens=settings.context.max_tokens,
    )
    monitor.start_session(session_id)

    allowed, evaluation = monitor.enforce_if_needed(state, transport, stage="post_turn")

    assert allowed is False
    assert monitor.status == "paused"
    assert evaluation.breaches[0]["code"] == "token_budget"
    events = session_store.list_events(session_id, event_types=["policy_decision"], limit=10)
    assert events
    assert events[-1].payload["action"] == "pause"
    checkpoints = session_store.list_events(
        session_id, event_types=["session_checkpoint"], limit=10
    )
    assert checkpoints[-1].payload["checkpoint_type"] == "health_policy"


def test_chat_health_policy_escalates_to_approval_and_resumes(test_env) -> None:
    _ = test_env
    session_id = "chat_health_approval"
    settings, session_store, approval_policy, transport = _services(session_id)
    state = _state()
    monitor = ChatHealthMonitor(
        policy=ChatHealthPolicy(action="approval", max_loop_warnings=1),
        session_store=session_store,
        approval_policy=approval_policy,
        context_max_tokens=settings.context.max_tokens,
    )
    monitor.start_session(session_id)
    monitor.record_loop_warning({"signal": "repeated_tool_signature"})

    allowed, evaluation = monitor.enforce_if_needed(state, transport, stage="post_turn")

    assert allowed is False
    assert monitor.status == "awaiting_approval"
    assert evaluation.breaches[0]["code"] == "loop_budget"
    assert monitor.request_id
    request = approval_policy.get_request(monitor.request_id)
    assert request is not None
    assert request["tool_name"] == "chat_health_policy"
    assert request["status"] == "pending"

    ok, _message = approval_policy.resolve_approval(
        monitor.request_id,
        approve=True,
        scope="agent",
        persist_rule=False,
    )
    assert ok is True
    monitor.sync_external_resolution()
    assert monitor.status == "ready"

    allowed, evaluation = monitor.enforce_if_needed(state, transport, stage="pre_turn")
    assert allowed is True
    assert evaluation.breaches == []


def test_default_health_policy_allows_multiple_loop_warnings() -> None:
    assert ChatHealthPolicy().max_loop_warnings == 3


def test_loop_warning_callback_does_not_cancel_on_warning_status(test_env) -> None:
    _ = test_env
    session_id = "chat_health_loop_warning_no_cancel"
    settings, session_store, approval_policy, _transport = _services(session_id)
    monitor = ChatHealthMonitor(
        policy=ChatHealthPolicy(action="approval", max_loop_warnings=1),
        session_store=session_store,
        approval_policy=approval_policy,
        context_max_tokens=settings.context.max_tokens,
    )
    monitor.start_session(session_id)
    state = _state()
    cancelled: list[bool] = []
    callback = _HealthPolicyCallback(
        monitor,
        [state],
        cancel_fn=lambda: cancelled.append(True),
    )

    callback.on_loop_warning({"status": "warning", "signal": "repeated_tool_signature"})
    assert cancelled == []
    assert state.health_label == "ok:100"

    callback.on_loop_warning({"status": "blocked", "signal": "repeated_tool_signature"})
    assert cancelled == [True]


def test_health_command_renders_snapshot_and_resume(test_env) -> None:
    _ = test_env
    session_id = "chat_health_command"
    settings, session_store, approval_policy, transport = _services(session_id)
    state = _state()
    monitor = ChatHealthMonitor(
        policy=ChatHealthPolicy(action="pause", max_loop_warnings=1),
        session_store=session_store,
        approval_policy=approval_policy,
        context_max_tokens=settings.context.max_tokens,
    )
    monitor.start_session(session_id)
    monitor.record_loop_warning({"signal": "repeat"})
    monitor.enforce_if_needed(state, transport, stage="post_turn")
    buf = io.StringIO()
    console = Console(file=buf, force_terminal=False, width=160)
    ctx = SimpleNamespace(
        console=console,
        health_monitor=monitor,
        transport=transport,
        print_json=lambda payload: console.print_json(data=payload),
    )

    command = HealthCommand(ctx)  # type: ignore[arg-type]
    command.handle(["/health"], state=state, ctx=ctx)  # type: ignore[arg-type]
    assert "Chat Health Snapshot" in buf.getvalue()

    command.handle(["/health", "resume"], state=state, ctx=ctx)  # type: ignore[arg-type]
    assert monitor.status == "ready"
