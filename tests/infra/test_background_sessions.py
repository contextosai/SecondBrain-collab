"""Tests for durable background agent sessions."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from brain.agent_harness import AgentRunTraceStore
from brain.background_sessions import runtime as background_runtime
from brain.background_sessions.agent_traces import background_session_trace_id
from brain.background_sessions.bridges import (
    ClaudeSessionAdapter,
    CodexSessionAdapter,
    ExternalBridgeStep,
    normalize_codex_approval_mode,
)
from brain.background_sessions.models import (
    BackgroundSessionCheckpoint,
    BackgroundSessionHealthPolicy,
    BackgroundSessionRecord,
    BackgroundSessionStartRequest,
)
from brain.background_sessions.registry import (
    SessionEngineRegistry,
    get_engine_registry,
)
from brain.background_sessions.runtime import (
    BackgroundSessionSupervisor,
    run_background_session_once,
    start_background_session,
)
from brain.background_sessions.store import BackgroundSessionStore
from brain.background_sessions.tracing import (
    child_traceparent,
    generate_traceparent,
    parse_traceparent,
    traceparent_for_session,
)
from brain.chat.session_store import SessionStore
from brain.memory import MemoryReviewQueueStore, MemoryStore
from brain.memory.models import Episode, EpisodicEvent
from brain.serve import create_serve_app
from brain.serve.services import build_services
from brain.superpowers.claude_bridge import BridgeResult
from brain.superpowers.environment_snapshot import build_environment_snapshot
from brain.superpowers.worker_policy import SuperpowerWorkerPolicy

pytestmark = [pytest.mark.integration]


def _auth_headers() -> dict[str, str]:
    return {"Authorization": "Bearer test-token"}


def test_codex_bridge_approval_mode_normalizes_native_ui_values() -> None:
    assert normalize_codex_approval_mode(None) == "suggest"
    assert normalize_codex_approval_mode("safe") == "suggest"
    assert normalize_codex_approval_mode("read_only") == "suggest"
    assert normalize_codex_approval_mode("auto_edit") == "auto-edit"
    assert normalize_codex_approval_mode("full") == "full-auto"
    assert normalize_codex_approval_mode("auto-edit") == "auto-edit"


def test_bridge_adapters_pass_session_name_and_skills(tmp_path) -> None:
    session = BackgroundSessionRecord(
        session_id="bg_bridge_skills",
        engine="codex",
        runner_kind="bridge",
        goal="Implement a focused change",
        cwd=str(tmp_path),
        approval_mode="auto_edit",
        metadata={
            "skills": ["workflow/pack"],
            "resolved_skills": [{"name": "code-review"}, {"name": "workflow-pack"}],
        },
    )
    step = ExternalBridgeStep(task="Implement a focused change", cwd=str(tmp_path))

    class _Bridge:
        def __init__(self) -> None:
            self.kwargs = {}

        def run(self, task, **kwargs):  # noqa: ANN001
            self.kwargs = {"task": task, **kwargs}
            return BridgeResult(ok=True, stdout="done", stderr="", returncode=0)

    codex = CodexSessionAdapter()
    codex.bridge = _Bridge()
    codex.run_step(session, step)

    assert codex.bridge.kwargs["session_name"] == "bg_bridge_skills"
    assert codex.bridge.kwargs["approval_mode"] == "auto-edit"
    assert codex.bridge.kwargs["skills"] == ["code-review", "workflow-pack", "pack"]

    claude_session = session.model_copy(update={"engine": "claude", "permission_mode": "plan"})
    claude = ClaudeSessionAdapter()
    claude.bridge = _Bridge()
    claude.run_step(claude_session, step)

    assert claude.bridge.kwargs["session_name"] == "bg_bridge_skills"
    assert claude.bridge.kwargs["permission_mode"] == "plan"
    assert claude.bridge.kwargs["skills"] == ["code-review", "workflow-pack", "pack"]


def test_bridge_checkpoint_preserves_structured_output_and_event_metadata() -> None:
    session = BackgroundSessionRecord(
        session_id="bg_bridge_checkpoint",
        engine="claude",
        runner_kind="bridge",
        goal="Review a diff",
    )
    result = BridgeResult(
        ok=True,
        stdout="Reviewed",
        stderr="",
        returncode=0,
        context_chars=123,
        structured_output={
            "status": "success",
            "summary": "Reviewed",
            "write_status": "no_op",
            "changed_files": [],
            "notes": ["ok"],
        },
        runtime_metadata={"model": "claude-test"},
        events=[{"type": "session.started"}, {"event": "session.completed"}],
    )

    payload = ClaudeSessionAdapter().checkpoint(session, result)

    assert payload["structured_output"]["summary"] == "Reviewed"
    assert payload["runtime_metadata"]["model"] == "claude-test"
    assert payload["event_count"] == 2
    assert payload["event_types"] == ["session.started", "session.completed"]


def test_environment_snapshot_is_offline_safe_and_bounded(tmp_path) -> None:
    snapshot = build_environment_snapshot(tmp_path, max_chars=700)

    assert snapshot.payload["cwd"] == str(tmp_path.resolve())
    assert snapshot.payload["git"]["is_repo"] is False
    assert len(snapshot.text) <= 700
    assert "Environment Snapshot" in snapshot.text


def test_environment_snapshot_detects_repo_hints() -> None:
    snapshot = build_environment_snapshot(Path.cwd(), max_chars=4000)

    assert snapshot.payload["git"]["is_repo"] is True
    assert snapshot.payload["repo_root"] == str(Path.cwd().resolve())
    assert {"uv", "make"} <= set(snapshot.payload["package_managers"])
    assert "uv run ruff check ." in snapshot.payload["validation_commands"]
    assert "docs/INDEX.md" in snapshot.payload["key_docs"]


def test_bridge_write_capability_uses_policy_default_modes(monkeypatch) -> None:
    policy = SuperpowerWorkerPolicy()
    policy.safety.codex_default_approval_mode = "auto-edit"
    policy.safety.claude_default_permission_mode = "acceptEdits"
    monkeypatch.setattr(background_runtime, "_load_bridge_worker_policy", lambda: policy)

    codex_record = BackgroundSessionRecord(
        session_id="bg_policy_codex",
        engine="codex",
        runner_kind="bridge",
        goal="Apply the fix",
        approval_mode="",
    )
    claude_record = BackgroundSessionRecord(
        session_id="bg_policy_claude",
        engine="claude",
        runner_kind="bridge",
        goal="Apply the fix",
        permission_mode="",
    )

    assert background_runtime._write_capable(codex_record) is True
    assert background_runtime._effective_codex_approval_mode(codex_record) == "auto-edit"
    assert background_runtime._write_capable(claude_record) is True
    assert background_runtime._effective_claude_permission_mode(claude_record) == "acceptEdits"


def test_bridge_context_can_inject_environment_without_persisting_payload(
    tmp_path, monkeypatch
) -> None:
    policy = SuperpowerWorkerPolicy()
    policy.context.include_environment_snapshot = True
    policy.context.include_vault_context = False
    policy.trace.persist_environment_snapshot = False
    monkeypatch.setattr(background_runtime, "_load_bridge_worker_policy", lambda: policy)

    record = BackgroundSessionRecord(
        session_id="bg_env_no_trace",
        engine="codex",
        runner_kind="bridge",
        goal="Inspect environment",
        cwd=str(tmp_path),
    )

    context, environment_payload = background_runtime._bridge_context_for_record(record)

    assert "Environment Snapshot" in context
    assert environment_payload is None


def test_native_background_session_completes_and_records_checkpoint(test_env, monkeypatch) -> None:
    _ = test_env
    services = build_services(enforce_approvals=True)

    async def _fake_send_chat(services_arg, payload):
        services_arg.event_log.log_chat_message(payload.session_id or "", "user", payload.message)
        services_arg.event_log.log_chat_message(
            payload.session_id or "", "assistant", "Background native answer"
        )
        SessionStore(services_arg.event_log).append_event(
            payload.session_id or "",
            "completed",
            {"session_id": payload.session_id, "text": "Background native answer"},
        )
        return {
            "session_id": payload.session_id,
            "message": "Background native answer",
            "approval_request_id": None,
        }

    monkeypatch.setattr("brain.serve.chat_runtime.send_chat", _fake_send_chat)

    record = start_background_session(
        services=services,
        request=BackgroundSessionStartRequest(goal="Explain the roadmap", detach=False),
        schedule=False,
    )
    result = run_background_session_once(record.session_id, services=services)
    store = BackgroundSessionStore(services.settings.paths.db_path)
    checkpoints = store.list_checkpoints(record.session_id)
    artifacts = store.list_artifacts(record.session_id)

    assert result.status == "completed"
    assert result.attempt_count == 1
    assert checkpoints
    assert checkpoints[0].checkpoint_type == "completed"
    assert {row.artifact_type for row in artifacts} == {"final_output"}
    trace = AgentRunTraceStore(services.settings.paths.state_dir).get(
        background_session_trace_id(record.session_id)
    )
    assert trace.task_run is not None
    assert trace.task_run.status == "completed"
    assert trace.task_run.session_id == record.session_id
    assert trace.task_run.artifact_refs == [f"session:{record.session_id}:final"]
    assert [event.event_type for event in trace.events] == [
        "background_session.queued",
        "background_session.started",
        "background_session.completed",
    ]


def test_background_session_retries_transient_native_failure(test_env, monkeypatch) -> None:
    _ = test_env
    services = build_services(enforce_approvals=True)

    async def _failing_send_chat(services_arg, payload):
        _ = (services_arg, payload)
        raise RuntimeError("temporary outage")

    monkeypatch.setattr("brain.serve.chat_runtime.send_chat", _failing_send_chat)

    record = start_background_session(
        services=services,
        request=BackgroundSessionStartRequest(
            goal="Retry transient work",
            detach=False,
            max_retries=1,
        ),
        schedule=False,
    )

    first = run_background_session_once(record.session_id, services=services)
    second = run_background_session_once(record.session_id, services=services)
    checkpoints = BackgroundSessionStore(services.settings.paths.db_path).list_checkpoints(
        record.session_id
    )

    assert first.status == "recovering"
    assert first.attempt_count == 1
    assert second.status == "failed"
    assert second.attempt_count == 2
    assert [row.checkpoint_type for row in checkpoints].count("retry_scheduled") == 1


def test_background_session_expiry_blocks_run(test_env, monkeypatch) -> None:
    _ = test_env
    services = build_services(enforce_approvals=True)

    async def _unexpected_send_chat(services_arg, payload):
        _ = (services_arg, payload)
        raise AssertionError("expired session should not run")

    monkeypatch.setattr("brain.serve.chat_runtime.send_chat", _unexpected_send_chat)

    record = start_background_session(
        services=services,
        request=BackgroundSessionStartRequest(
            goal="Expired work",
            detach=False,
            expires_at="2000-01-01T00:00:00+00:00",
        ),
        schedule=False,
    )
    result = run_background_session_once(record.session_id, services=services)
    checkpoints = BackgroundSessionStore(services.settings.paths.db_path).list_checkpoints(
        record.session_id
    )

    assert result.status == "failed"
    assert result.attempt_count == 0
    assert result.metadata["last_error_code"] == "expired"
    assert checkpoints[0].checkpoint_type == "expired"


def test_native_background_session_waits_for_approval(test_env, monkeypatch) -> None:
    _ = test_env
    services = build_services(enforce_approvals=True)

    async def _fake_send_chat(services_arg, payload):
        request_id = services_arg.approval_policy.create_approval_request(
            session_id=str(payload.session_id or ""),
            agent_id="background_session",
            tool_name="write_file",
            person_id="local_cli",
            payload={"display": "write file", "pattern": "bg:test", "reason": "needs approval"},
        )
        return {
            "session_id": payload.session_id,
            "message": "Approval required",
            "approval_request_id": request_id,
        }

    monkeypatch.setattr("brain.serve.chat_runtime.send_chat", _fake_send_chat)

    record = start_background_session(
        services=services,
        request=BackgroundSessionStartRequest(goal="Write to the vault", detach=False),
        schedule=False,
    )
    result = run_background_session_once(record.session_id, services=services)

    assert result.status == "awaiting_approval"
    assert result.approval_request_id


def test_sleep_time_background_session_emits_reviewable_memory_proposals(test_env) -> None:
    _ = test_env
    services = build_services(enforce_approvals=True)
    memory_store = MemoryStore(services.settings.paths.db_path, event_log=services.event_log)

    for idx in range(2):
        episode = memory_store.ep_create(
            Episode(
                episode_id=f"ep_sleep_time_{idx}",
                episode_type="session",
                session_id=f"sleep_source_{idx}",
                title=f"Sleep source {idx}",
            )
        )
        memory_store.ee_append(
            EpisodicEvent(
                event_id=f"ee_sleep_time_{idx}",
                episode_id=episode.episode_id,
                ts="",
                seq_no=0,
                event_type="outcome",
                actor="assistant",
                summary="Operator prefers concise incident summaries.",
                detail={
                    "working_memory": [
                        {
                            "memory_type": "preference_signal",
                            "content": "Operator prefers concise incident summaries.",
                            "confidence": 0.95,
                            "metadata": {"source_type": "user_stated"},
                        }
                    ]
                },
                entities=["incident-response"],
                session_id=episode.session_id,
                trace_id=None,
                created_at="",
            )
        )

    record = start_background_session(
        services=services,
        request=BackgroundSessionStartRequest(
            goal="Convert recent history into reusable future context.",
            detach=False,
            metadata={
                "sleep_time": True,
                "scout_kind": "sleep_time",
                "sleep_time_min_repeats": 2,
                "sleep_time_lookback_days": 30,
            },
        ),
        schedule=False,
    )
    result = run_background_session_once(record.session_id, services=services)

    assert result.status == "completed"
    checkpoints = BackgroundSessionStore(services.settings.paths.db_path).list_checkpoints(
        record.session_id
    )
    checkpoint_types = [row.checkpoint_type for row in reversed(checkpoints)]
    assert "reflection" in checkpoint_types
    assert "memory_consolidation" in checkpoint_types
    assert "review_proposed" in checkpoint_types

    review_rows = MemoryReviewQueueStore(
        services.settings.paths.db_path,
        event_log=services.event_log,
    ).list(source_run_id=record.session_id, limit=10)
    assert len(review_rows) == 1
    assert review_rows[0].surface == "sleep_time"
    assert review_rows[0].items
    assert "concise incident summaries" in review_rows[0].items[0].statement.lower()


def test_bridge_failure_maps_low_credit(test_env, monkeypatch) -> None:
    _ = test_env
    services = build_services(enforce_approvals=True)

    class _StubAdapter:
        def start_session(self, session):  # noqa: ANN001
            _ = session

        def run_step(self, session, step):  # noqa: ANN001
            _ = (session, step)
            return SimpleNamespace(
                ok=False,
                stdout="",
                stderr="Credit balance is too low",
                returncode=1,
                context_chars=0,
            )

        def resume(self, session, step):  # noqa: ANN001
            return self.run_step(session, step)

        def checkpoint(self, session, result):  # noqa: ANN001
            _ = session
            return {"stderr": result.stderr}

        def cancel(self, session):  # noqa: ANN001
            _ = session

        def render_user_output(self, result):  # noqa: ANN001
            return result.stderr

    monkeypatch.setattr(
        "brain.background_sessions.runtime._bridge_adapter",
        lambda record: _StubAdapter(),
    )

    record = start_background_session(
        services=services,
        request=BackgroundSessionStartRequest(
            goal="Refactor the planner",
            engine="claude",
            runner_kind="bridge",
            no_context=True,
            detach=False,
        ),
        schedule=False,
    )
    result = run_background_session_once(record.session_id, services=services)

    assert result.status == "failed"
    assert result.metadata["last_error_code"] == "low_credit"


def test_detached_bridge_session_checkpoint_contains_engine_payload(test_env, monkeypatch) -> None:
    _ = test_env
    services = build_services(enforce_approvals=True)

    class _StubAdapter:
        engine = "codex"

        def start_session(self, session):  # noqa: ANN001
            _ = session

        def run_step(self, session, step):  # noqa: ANN001
            _ = (session, step)
            return BridgeResult(
                ok=True,
                stdout="Implemented in suggest mode.",
                stderr="",
                returncode=0,
                context_chars=len(step.context_preamble),
                structured_output={
                    "status": "success",
                    "summary": "Implemented in suggest mode.",
                    "write_status": "no_op",
                    "changed_files": [],
                    "notes": ["stubbed"],
                },
                events=[{"type": "turn.started"}, {"type": "turn.completed"}],
            )

        def resume(self, session, step):  # noqa: ANN001
            return self.run_step(session, step)

        def checkpoint(self, session, result):  # noqa: ANN001
            _ = session
            return {
                "structured_output": result.structured_output,
                "event_count": len(result.events),
                "event_types": [event["type"] for event in result.events],
                "context_chars": result.context_chars,
            }

        def cancel(self, session):  # noqa: ANN001
            _ = session

        def render_user_output(self, result):  # noqa: ANN001
            return result.structured_output["summary"]

    monkeypatch.setattr(
        "brain.background_sessions.runtime._bridge_adapter",
        lambda record: _StubAdapter(),
    )

    record = start_background_session(
        services=services,
        request=BackgroundSessionStartRequest(
            goal="Implement a tiny worker-policy change",
            cwd=str(Path.cwd()),
            engine="codex",
            runner_kind="bridge",
            no_context=True,
            detach=False,
            metadata={"skills": ["workflow/pack"]},
        ),
        schedule=False,
    )
    result = run_background_session_once(record.session_id, services=services)
    checkpoints = BackgroundSessionStore(services.settings.paths.db_path).list_checkpoints(
        record.session_id
    )
    completed = next(row for row in checkpoints if row.checkpoint_type == "completed")

    assert result.status == "completed"
    assert (
        completed.engine_payload["structured_output"]["summary"] == "Implemented in suggest mode."
    )
    assert completed.engine_payload["event_types"] == ["turn.started", "turn.completed"]
    assert completed.engine_payload["environment_snapshot"]["git"]["is_repo"] is True


def test_native_agentic_background_session_emits_step_progress(test_env, monkeypatch) -> None:
    _ = test_env
    services = build_services(enforce_approvals=True)

    class _StubAgenticRuntime:
        def __init__(self, *, event_log, callbacks, commit_gate=None, commit_gate_root=None):  # noqa: ANN001
            _ = (event_log, commit_gate, commit_gate_root)
            self._callbacks = callbacks

        def run(self, goal, ctx):  # noqa: ANN001
            _ = (goal, ctx)
            self._callbacks.on_step_progress("step-1", "Inspect files", "running", 0)
            self._callbacks.on_step_progress("step-1", "Inspect files", "completed", 0)
            return SimpleNamespace(run_id="run_123", final_answer="Agentic session complete")

    monkeypatch.setattr(
        "brain.background_sessions.runtime.AgenticRuntime",
        _StubAgenticRuntime,
    )

    record = start_background_session(
        services=services,
        request=BackgroundSessionStartRequest(
            goal="Inspect the repo",
            cwd=str(test_env["temp_dir"]),
            engine="native",
            runner_kind="agentic",
            detach=False,
        ),
        schedule=False,
    )
    result = run_background_session_once(record.session_id, services=services)
    events = SessionStore(services.event_log).list_events(record.session_id, limit=50)
    artifacts = BackgroundSessionStore(services.settings.paths.db_path).list_artifacts(
        record.session_id
    )
    event_types = [event.type for event in events]
    step_payloads = [event.payload for event in events if event.type == "step_progress"]
    session_state_payloads = [event.payload for event in events if event.type == "session_state"]
    artifact_types = {row.artifact_type for row in artifacts}

    assert result.status == "completed"
    assert "step_progress" in event_types
    assert "session_checkpoint" in event_types
    assert "session_state" in event_types
    assert [payload["status"] for payload in step_payloads] == ["running", "completed"]
    assert any(payload.get("provider") == "openai" for payload in session_state_payloads)
    assert {"task_graph", "workspace", "agentic_run", "final_output"} <= artifact_types


def test_background_session_resume_can_branch_from_checkpoint(test_env, monkeypatch) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    monkeypatch.setattr(
        "brain.background_sessions.runtime.spawn_session_worker",
        lambda session_id, **kw: SimpleNamespace(pid=4242),
    )

    start = client.post(
        "/sessions/start",
        headers=_auth_headers(),
        json={
            "session_id": "bg_branch_source",
            "goal": "Inspect the repo",
            "engine": "native",
            "runner_kind": "agentic",
            "detach": True,
        },
    )
    assert start.status_code == 200

    SessionStore(app.state.services.event_log).append_event(
        "bg_branch_source",
        "session_checkpoint",
        {
            "session_id": "bg_branch_source",
            "checkpoint_type": "continuity",
            "status": "compacted",
            "summary_text": "Preserved delegated work state.",
            "resume_cursor": "bg:checkpoint:1",
            "continuity": {"summary": "Preserved delegated work state."},
        },
    )

    resume = client.post(
        "/sessions/bg_branch_source/resume",
        headers=_auth_headers(),
        json={
            "detach": True,
            "resume_cursor": "bg:checkpoint:1",
            "target_session_id": "bg_branch_child",
        },
    )
    assert resume.status_code == 200
    payload = resume.json()
    assert payload["branched"] is True
    assert payload["session"]["session_id"] == "bg_branch_child"
    assert payload["session"]["health"]["session_id"] == "bg_branch_child"
    assert payload["health"]["session_id"] == "bg_branch_child"

    detail = client.get("/sessions/bg_branch_child", headers=_auth_headers())
    assert detail.status_code == 200
    detail_payload = detail.json()
    assert detail_payload["chat"]["messages"][0]["role"] == "system"
    assert detail_payload["session"]["parent_session_id"] == "bg_branch_source"
    assert detail_payload["session"]["branch_resume_cursor"] == "bg:checkpoint:1"


def test_background_session_supervisor_recovers_stale_session(test_env, monkeypatch) -> None:
    _ = test_env
    services = build_services(enforce_approvals=True)
    store = BackgroundSessionStore(services.settings.paths.db_path)
    created = start_background_session(
        services=services,
        request=BackgroundSessionStartRequest(goal="Recover me", detach=False),
        schedule=False,
    )
    record = store.update(created.session_id, status="running", process_id=999999)

    monkeypatch.setattr(
        "brain.background_sessions.runtime.spawn_session_worker",
        lambda session_id, **kw: SimpleNamespace(pid=4321),
    )
    monkeypatch.setattr(
        "brain.background_sessions.runtime.process_is_alive",
        lambda pid: False,
    )

    supervisor = BackgroundSessionSupervisor(services=services, enabled=True, interval_seconds=1)
    started = supervisor.recover_once(trigger="test")
    refreshed = store.get(record.session_id)

    assert record.session_id in started
    assert refreshed is not None
    assert refreshed.status == "recovering"
    assert refreshed.process_id == 4321


def test_health_policy_escalates_recovery_to_operator_approval(test_env, monkeypatch) -> None:
    _ = test_env
    services = build_services(enforce_approvals=True)
    store = BackgroundSessionStore(services.settings.paths.db_path)
    record = start_background_session(
        services=services,
        request=BackgroundSessionStartRequest(
            goal="Recover with a loop risk",
            detach=False,
            health_policy=BackgroundSessionHealthPolicy(
                action="approval",
                max_loop_warnings=1,
            ),
        ),
        schedule=False,
    )
    session_store = SessionStore(services.event_log)
    session_store.append_event(
        record.session_id,
        "loop_warning",
        {"status": "blocked", "reason": "same plan repeated"},
    )
    record = store.update(record.session_id, status="recovering")
    monkeypatch.setattr(
        "brain.background_sessions.runtime.spawn_session_worker",
        lambda session_id, **kw: SimpleNamespace(pid=9999),
    )

    supervisor = BackgroundSessionSupervisor(services=services, enabled=True, interval_seconds=1)
    started = supervisor.recover_once(trigger="test")
    refreshed = store.get(record.session_id)

    assert started == []
    assert refreshed is not None
    assert refreshed.status == "awaiting_approval"
    assert refreshed.approval_request_id
    approval = services.approval_policy.get_request(refreshed.approval_request_id)
    assert approval is not None
    assert approval["tool_name"] == "health_policy"
    assert approval["payload"]["health_policy_action"] == "approval"
    assert approval["payload"]["risk_flags"][0]["code"] == "loop_budget"
    checkpoints = store.list_checkpoints(record.session_id)
    assert checkpoints[0].checkpoint_type == "health_policy"

    ok, _message = services.approval_policy.resolve_approval(
        refreshed.approval_request_id,
        approve=True,
        persist_rule=False,
    )
    assert ok is True
    resumed = supervisor.resume_session(record.session_id)
    assert resumed.approval_request_id is None
    assert resumed.process_id == 9999
    assert resumed.metadata["health_policy_enforcement"]["approved_fingerprint"]


def test_health_policy_can_auto_pause_on_budget_breach(test_env, monkeypatch) -> None:
    _ = test_env
    services = build_services(enforce_approvals=True)
    store = BackgroundSessionStore(services.settings.paths.db_path)
    record = start_background_session(
        services=services,
        request=BackgroundSessionStartRequest(
            goal="Pause if token budget burns",
            detach=False,
            health_policy=BackgroundSessionHealthPolicy(
                action="pause",
                max_total_tokens=10,
            ),
        ),
        schedule=False,
    )
    SessionStore(services.event_log).append_event(
        record.session_id,
        "usage",
        {"input_tokens": 8, "output_tokens": 4},
    )
    record = store.update(record.session_id, status="recovering")
    monkeypatch.setattr(
        "brain.background_sessions.runtime.spawn_session_worker",
        lambda session_id, **kw: SimpleNamespace(pid=9999),
    )

    supervisor = BackgroundSessionSupervisor(services=services, enabled=True, interval_seconds=1)
    started = supervisor.recover_once(trigger="test")
    refreshed = store.get(record.session_id)

    assert started == []
    assert refreshed is not None
    assert refreshed.status == "paused"
    assert refreshed.approval_request_id is None
    enforcement = refreshed.metadata["health_policy_enforcement"]
    assert enforcement["action"] == "pause"
    assert enforcement["breaches"][0]["code"] == "token_budget"


def test_serve_sessions_api_exposes_background_session(test_env, monkeypatch) -> None:
    _ = test_env
    monkeypatch.setattr(
        "brain.background_sessions.runtime.spawn_session_worker",
        lambda session_id, **kw: SimpleNamespace(pid=2468),
    )
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    headers = {"Authorization": "Bearer test-token"}
    start = client.post(
        "/sessions/start",
        headers=headers,
        json={
            "goal": "Inspect the repo",
            "engine": "native",
            "detach": True,
            "max_retries": 2,
            "expires_at": "2099-01-01T00:00:00+00:00",
            "health_policy": {
                "enabled": True,
                "action": "pause",
                "max_total_tokens": 12345,
            },
        },
    )
    assert start.status_code == 200
    session_id = start.json()["session"]["session_id"]
    assert start.json()["session"]["max_retries"] == 2
    assert start.json()["session"]["expires_at"] == "2099-01-01T00:00:00+00:00"
    assert start.json()["session"]["health"]["session_id"] == session_id
    assert start.json()["health"]["session_id"] == session_id
    assert start.json()["session"]["metadata"]["health_policy"]["action"] == "pause"
    assert start.json()["health"]["policy"]["health"]["max_total_tokens"] == 12345

    detail = client.get(f"/sessions/{session_id}", headers=headers)
    assert detail.status_code == 200
    payload = detail.json()
    assert payload["session"]["session_id"] == session_id
    assert payload["session"]["status"] == "queued"
    assert payload["artifacts"] == []
    assert payload["health"]["session_id"] == session_id
    assert "recovery" in payload["health"]
    assert "budget" in payload["health"]
    assert payload["channel"]["session_id"] == session_id
    assert {item["participant_id"] for item in payload["channel"]["participants"]} >= {
        "runtime:secondbrain",
        f"agent:{session_id}",
    }
    assert any(row["event_type"] == "session_state" for row in payload["runtime_events"])
    assert {hint["action"] for hint in payload["resume_hints"]} == {"resume", "cancel"}

    pause = client.post(f"/sessions/{session_id}/pause", headers=headers)
    assert pause.status_code == 200
    assert pause.json()["session"]["status"] == "paused"
    assert pause.json()["health"]["status"] == "paused"

    cancel = client.post(f"/sessions/{session_id}/cancel", headers=headers)
    assert cancel.status_code == 200
    assert cancel.json()["health"]["status"] == "cancelled"
    trace = AgentRunTraceStore(app.state.settings.paths.state_dir).get(
        background_session_trace_id(session_id)
    )
    assert trace.task_run is not None
    assert trace.task_run.status == "cancelled"
    assert trace.events[-1].event_type == "background_session.cancelled"
    with client.stream(
        "GET",
        f"/sessions/{session_id}/health/stream",
        headers=headers,
    ) as response:
        assert response.status_code == 200
        first_data = next(
            line.removeprefix("data: ")
            for line in response.iter_lines()
            if line.startswith("data: ")
        )
    health_event = json.loads(first_data)
    assert health_event["type"] == "health_snapshot"
    assert health_event["payload"]["session_id"] == session_id
    assert health_event["payload"]["health"]["status"] == "cancelled"

    stream_events = client.get("/stream-events", headers=headers)
    assert stream_events.status_code == 200
    assert "session_state" in stream_events.json()["event_types"]
    assert "session_checkpoint" in stream_events.json()["event_types"]
    assert "tool_outcome" in stream_events.json()["event_types"]
    assert "context_warning" in stream_events.json()["event_types"]
    assert "step_progress" in stream_events.json()["event_types"]


def test_serve_sessions_api_branches_and_recovers_from_checkpoint(test_env, monkeypatch) -> None:
    _ = test_env
    monkeypatch.setattr(
        "brain.background_sessions.runtime.spawn_session_worker",
        lambda session_id, **kw: SimpleNamespace(pid=9753),
    )
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    headers = _auth_headers()

    start = client.post(
        "/sessions/start",
        headers=headers,
        json={
            "session_id": "bg_api_branch_source",
            "goal": "Inspect checkpoint branch API",
            "engine": "native",
            "runner_kind": "agentic",
            "detach": True,
        },
    )
    assert start.status_code == 200

    store = BackgroundSessionStore(app.state.settings.paths.db_path)
    checkpoint = store.add_checkpoint(
        BackgroundSessionCheckpoint(
            session_id="bg_api_branch_source",
            sequence=store.next_checkpoint_sequence("bg_api_branch_source"),
            checkpoint_type="continuity",
            status="ready",
            summary_text="Checkpoint branch point.",
            context={"summary": "Checkpoint branch point."},
            resume_cursor="bg:checkpoint:api",
        )
    )

    detail = client.get("/sessions/bg_api_branch_source", headers=headers)
    assert detail.status_code == 200
    assert any(row["event_type"] == "checkpoint" for row in detail.json()["runtime_events"])

    branch = client.post(
        "/sessions/bg_api_branch_source/branch",
        headers=headers,
        json={
            "from_checkpoint": checkpoint.checkpoint_id,
            "goal": "Continue from checkpoint through API",
            "detach": True,
        },
    )
    assert branch.status_code == 200
    branch_payload = branch.json()
    branch_session_id = branch_payload["session"]["session_id"]
    assert branch_payload["branched"] is True
    assert branch_payload["parent_session_id"] == "bg_api_branch_source"
    assert branch_payload["checkpoint"]["checkpoint_id"] == checkpoint.checkpoint_id
    assert branch_payload["session"]["parent_session_id"] == "bg_api_branch_source"
    assert branch_payload["session"]["branch_resume_cursor"] == "bg:checkpoint:api"

    expired = client.post(
        f"/sessions/{branch_session_id}/recover",
        headers=headers,
        json={"action": "expire", "detach": True},
    )
    assert expired.status_code == 200
    assert expired.json()["action"] == "expire"
    assert expired.json()["session"]["status"] == "failed"
    assert expired.json()["resume_hints"][0]["action"] == "resume"
    trace = AgentRunTraceStore(app.state.settings.paths.state_dir).get(
        background_session_trace_id(branch_session_id)
    )
    assert trace.task_run is not None
    assert trace.task_run.status == "failed"
    assert trace.events[-1].event_type == "background_session.expired"


# ---------------------------------------------------------------------------
# W3C Traceparent
# ---------------------------------------------------------------------------


def test_generate_traceparent_produces_valid_w3c_format() -> None:
    tp = generate_traceparent()
    parts = tp.split("-")
    assert len(parts) == 4
    assert parts[0] == "00"
    assert len(parts[1]) == 32
    assert len(parts[2]) == 16
    assert parts[3] == "01"


def test_generate_traceparent_with_explicit_ids() -> None:
    tp = generate_traceparent(trace_id="abcd1234" * 4, parent_id="1122334455667788")
    parsed = parse_traceparent(tp)
    assert parsed is not None
    assert parsed["trace_id"] == "abcd1234abcd1234abcd1234abcd1234"
    assert parsed["parent_id"] == "1122334455667788"


def test_child_traceparent_preserves_trace_id() -> None:
    parent = generate_traceparent(trace_id="a" * 32)
    child = child_traceparent(parent)
    parent_parsed = parse_traceparent(parent)
    child_parsed = parse_traceparent(child)
    assert parent_parsed is not None
    assert child_parsed is not None
    assert child_parsed["trace_id"] == parent_parsed["trace_id"]
    assert child_parsed["parent_id"] != parent_parsed["parent_id"]


def test_traceparent_for_session_is_deterministic() -> None:
    sid = "bg_abc123"
    tp1 = traceparent_for_session(sid)
    tp2 = traceparent_for_session(sid)
    assert tp1 == tp2
    assert parse_traceparent(tp1) is not None


def test_parse_traceparent_rejects_malformed() -> None:
    assert parse_traceparent("") is None
    assert parse_traceparent("01-abc-def-01") is None
    assert parse_traceparent("00-short-a-01") is None


def test_background_session_gets_traceparent_in_metadata(test_env) -> None:
    _ = test_env
    services = build_services(enforce_approvals=True)
    record = start_background_session(
        services=services,
        request=BackgroundSessionStartRequest(goal="Check traceparent", detach=False),
        schedule=False,
    )
    assert "traceparent" in record.metadata
    tp = record.metadata["traceparent"]
    parsed = parse_traceparent(tp)
    assert parsed is not None
    assert len(parsed["trace_id"]) == 32


def test_session_state_event_includes_traceparent(test_env, monkeypatch) -> None:
    _ = test_env
    services = build_services(enforce_approvals=True)

    async def _fake_send_chat(services_arg, payload):
        return {"session_id": payload.session_id, "message": "done", "approval_request_id": None}

    monkeypatch.setattr("brain.serve.chat_runtime.send_chat", _fake_send_chat)

    record = start_background_session(
        services=services,
        request=BackgroundSessionStartRequest(goal="Emit state", detach=False),
        schedule=False,
    )
    run_background_session_once(record.session_id, services=services)

    events = SessionStore(services.event_log).list_events(record.session_id, limit=50)
    state_events = [e for e in events if e.type == "session_state"]
    assert state_events
    for se in state_events:
        assert "traceparent" in se.payload
        assert parse_traceparent(se.payload["traceparent"]) is not None


# ---------------------------------------------------------------------------
# Engine Adapter Registry
# ---------------------------------------------------------------------------


def test_engine_registry_builds_known_engines() -> None:
    registry = get_engine_registry()
    assert registry.has("claude")
    assert registry.has("codex")
    assert sorted(["claude", "codex"]) == [n for n in registry.names() if n in ("claude", "codex")]


def test_engine_registry_raises_for_unknown_engine() -> None:
    registry = get_engine_registry()
    try:
        registry.build("unknown_engine_xyz")
        assert False, "Expected ValueError"
    except ValueError as exc:
        assert "unknown_engine_xyz" in str(exc)
        assert "Registered engines" in str(exc)


def test_engine_registry_allows_custom_registration() -> None:
    registry = SessionEngineRegistry()

    class _Stub:
        engine = "stub"

        def start_session(self, s):  # noqa: ANN001
            ...

        def run_step(self, s, step):  # noqa: ANN001
            ...

        def checkpoint(self, s, r):  # noqa: ANN001
            return {}

        def resume(self, s, step):  # noqa: ANN001
            ...

        def cancel(self, s):  # noqa: ANN001
            ...

        def render_user_output(self, r):  # noqa: ANN001
            return ""

    registry.register("stub", _Stub)
    adapter = registry.build("stub")
    assert isinstance(adapter, _Stub)
    assert registry.has("stub")


def test_engine_registry_unregister_removes_engine() -> None:
    registry = SessionEngineRegistry()
    registry.register("temp_engine", lambda: None)  # type: ignore[arg-type]
    assert registry.has("temp_engine")
    registry.unregister("temp_engine")
    assert not registry.has("temp_engine")


# ---------------------------------------------------------------------------
# Supervisor exponential backoff
# ---------------------------------------------------------------------------


def test_supervisor_backoff_increases_with_empty_loops() -> None:
    services_stub = SimpleNamespace(settings=SimpleNamespace(paths=SimpleNamespace(db_path=None)))
    supervisor = BackgroundSessionSupervisor(
        services=services_stub,  # type: ignore[arg-type]
        enabled=False,
        interval_seconds=1,
        backoff_base=1.0,
        backoff_max=32.0,
        jitter_factor=0.0,
    )
    delays = []
    for _ in range(6):
        supervisor._consecutive_empty_loops += 1
        delays.append(supervisor._backoff_delay())

    for i in range(1, len(delays)):
        assert delays[i] >= delays[i - 1], f"delay should not shrink: {delays}"
    assert delays[-1] <= 32.0


def test_supervisor_backoff_resets_to_base_when_sessions_start() -> None:
    services_stub = SimpleNamespace(settings=SimpleNamespace(paths=SimpleNamespace(db_path=None)))
    supervisor = BackgroundSessionSupervisor(
        services=services_stub,  # type: ignore[arg-type]
        enabled=False,
        interval_seconds=1,
        backoff_base=1.0,
        backoff_max=32.0,
        jitter_factor=0.0,
    )
    supervisor._consecutive_empty_loops = 5
    high_delay = supervisor._backoff_delay()
    supervisor._consecutive_empty_loops = 0
    low_delay = supervisor._backoff_delay()
    assert high_delay > low_delay


def test_supervisor_backoff_respects_jitter_bounds() -> None:
    services_stub = SimpleNamespace(settings=SimpleNamespace(paths=SimpleNamespace(db_path=None)))
    supervisor = BackgroundSessionSupervisor(
        services=services_stub,  # type: ignore[arg-type]
        enabled=False,
        interval_seconds=1,
        backoff_base=4.0,
        backoff_max=64.0,
        jitter_factor=0.5,
    )
    supervisor._consecutive_empty_loops = 2
    for _ in range(50):
        delay = supervisor._backoff_delay()
        assert delay >= 4.0 * 0.5, f"delay below min: {delay}"
        assert delay <= 64.0 * 1.5, f"delay above max: {delay}"
