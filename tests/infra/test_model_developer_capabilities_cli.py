from __future__ import annotations
import pytest

import json

from typer.testing import CliRunner

from brain.background_sessions.models import BackgroundSessionCheckpoint, BackgroundSessionRecord
from brain.background_sessions.store import BackgroundSessionStore
from brain.chat.session_store import SessionStore
from brain.agent_runtime.policy import PermissionPolicy
from brain.cli import app
from brain.config import get_settings
from brain.institutional import MemoryWriteItem, MemoryWriteProposal
from brain.memory import MemoryReviewQueueStore
from brain.obs import DecisionTraceStore, RuntimeObservationStore
from brain.state import EventLog, run_migrations

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_policy_simulate_command_json_persists_audit_row(test_env) -> None:
    _ = test_env
    result = runner.invoke(
        app,
        ["policy", "simulate", "--command", "rm -rf /tmp/example", "--json"],
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    simulation = payload["policy_simulation"]
    assert simulation["input_kind"] == "command"
    assert simulation["decision"] == "denied"
    assert simulation["simulation_id"].startswith("polsim_")


def test_approvals_ledger_projects_existing_requests(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    policy = PermissionPolicy(settings.paths.db_path, approval_mode="safe")
    request_id = policy.create_approval_request(
        session_id="ledger_session",
        agent_id="agent_ledger",
        tool_name="run_command",
        person_id="user",
        payload={
            "argv": ["touch", "note.txt"],
            "pattern": "cmdsha:test",
            "reason": "write requires approval",
            "subject": "Command",
        },
    )

    result = runner.invoke(app, ["approvals", "ledger", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    row = next(item for item in payload["approvals"] if item["request_id"] == request_id)
    assert row["source_surface"] == "run_command"
    assert row["decision"] == "pending"
    assert row["action_pattern"] == "cmdsha:test"


def test_providers_matrix_and_routes_json(test_env) -> None:
    _ = test_env
    settings = get_settings()
    store = RuntimeObservationStore(settings.paths.db_path)
    store.emit_event(
        surface="chat_repl",
        event_type="turn.fallback",
        session_id="provider_routes_session",
        turn_id="turn_1",
        provider="openai",
        model="gpt-5-mini",
        payload={
            "requested_provider": "openai",
            "requested_model": "gpt-5-mini",
            "responding_provider": "local",
            "responding_model": "local-echo",
            "provider_failures": [{"provider": "openai", "reason": "missing key"}],
        },
        metrics={"cost_usd": 0.0},
    )

    matrix = runner.invoke(app, ["providers", "matrix", "--json"])
    assert matrix.exit_code == 0
    matrix_payload = json.loads(matrix.stdout)
    openai = next(row for row in matrix_payload["providers"] if row["provider"] == "openai")
    assert "tool_calls" in openai
    assert "setup_requirements" in openai

    routes = runner.invoke(app, ["providers", "routes", "--json"])
    assert routes.exit_code == 0
    routes_payload = json.loads(routes.stdout)
    assert any(row["actual_provider"] == "local" for row in routes_payload["routes"])


def test_context_doctor_json_reports_health_sections(test_env) -> None:
    _ = test_env
    result = runner.invoke(app, ["context", "doctor", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert {"status", "warnings", "file_hashes", "vector_index"} <= set(payload)
    assert "promoted_artifacts" in payload
    assert "memory_index" in payload
    assert "context_budget" in payload


def test_quality_replay_create_links_evidence(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    trace_store = DecisionTraceStore(settings.paths.db_path)
    trace_id = trace_store.record(
        request_id="req_replay_create",
        task_graph_id="task_replay_create",
        goal="Replay create source",
        status="failed",
        started_at="2026-04-28T00:00:00+00:00",
        ended_at="2026-04-28T00:00:01+00:00",
        latency_ms=100,
        session_id="replay-create-session",
        metadata={"route": "repl_prompt"},
    )

    result = runner.invoke(
        app,
        ["quality", "replay-create", "--trace-id", trace_id, "--json"],
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["status"] == "created"
    assert payload["evidence_link"]["trace_id"] == trace_id
    assert payload["replay_case"]["target_suite"] == "internal_replay:repl_prompt"


def test_memory_review_summary_exposes_provenance(test_env) -> None:
    _ = test_env
    settings = get_settings()
    store = MemoryReviewQueueStore(settings.paths.db_path)
    proposal = MemoryWriteProposal(
        task_id="memory_summary_task",
        items=[
            MemoryWriteItem(
                statement="The project prefers conservative durable memory writes.",
                memory_type="semantic",
                confidence=0.82,
                provenance=["trace:trace_memory_summary", "evidence:ev_1"],
            )
        ],
    )
    queued = store.enqueue(
        proposal,
        source_trace_id="trace_memory_summary",
        source_run_id="session_memory_summary",
        surface="test",
    )

    result = runner.invoke(app, ["memory", "review-summary", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    row = next(item for item in payload["proposals"] if item["proposal_id"] == queued.proposal_id)
    assert row["provenance"]["source_trace_id"] == "trace_memory_summary"
    assert row["evidence_refs"] == ["evidence:ev_1", "trace:trace_memory_summary"]


def test_sessions_show_json_includes_runtime_events_and_recovery_hints(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)
    session_store = SessionStore(event_log)
    session_store.create(
        "runtime-events-session",
        provider="openai",
        model="gpt-5-mini",
        title="Runtime events",
    )
    session_store.append_event(
        "runtime-events-session",
        "tool_outcome",
        {"tool_name": "read_file", "status": "ok", "trace_id": "trace_runtime_events"},
    )
    bg_store = BackgroundSessionStore(settings.paths.db_path)
    bg_store.create(
        BackgroundSessionRecord(
            session_id="runtime-events-session",
            engine="native",
            runner_kind="chat",
            status="paused",
            title="Runtime events",
            goal="Inspect runtime events",
            provider="openai",
            model="gpt-5-mini",
        )
    )
    bg_store.add_checkpoint(
        BackgroundSessionCheckpoint(
            session_id="runtime-events-session",
            sequence=1,
            checkpoint_type="state",
            status="paused",
            summary_text="Paused after first tool.",
            resume_cursor="cursor-1",
        )
    )

    result = runner.invoke(app, ["sessions", "show", "runtime-events-session", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert any(row["event_type"] == "tool_outcome" for row in payload["runtime_events"])
    assert any(row["event_type"] == "checkpoint" for row in payload["runtime_events"])
    assert payload["resume_hints"][0]["action"] == "resume"


def test_sessions_branch_and_recover_json(monkeypatch, test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    bg_store = BackgroundSessionStore(settings.paths.db_path)
    parent = bg_store.create(
        BackgroundSessionRecord(
            session_id="branch-source-session",
            engine="native",
            runner_kind="chat",
            status="paused",
            title="Branch source",
            goal="Original goal",
            provider="openai",
            model="gpt-5-mini",
            metadata={"operator": "test"},
        )
    )
    checkpoint = bg_store.add_checkpoint(
        BackgroundSessionCheckpoint(
            session_id=parent.session_id,
            sequence=3,
            checkpoint_type="state",
            status="paused",
            summary_text="Ready to branch.",
            resume_cursor="cursor-branch",
        )
    )

    def fake_start_background_session(*, services, request, schedule):
        assert schedule is True
        return BackgroundSessionStore(services.settings.paths.db_path).create(
            BackgroundSessionRecord(
                session_id=request.session_id,
                engine=request.engine,
                runner_kind=request.runner_kind,
                status="queued",
                title=request.title,
                goal=request.goal,
                cwd=request.cwd,
                provider=request.provider,
                model=request.model or "",
                web_mode=request.web_mode,
                top_k=request.top_k,
                parent_session_id=request.parent_session_id,
                branch_source_event_id=request.branch_source_event_id,
                branch_resume_cursor=request.branch_resume_cursor,
                metadata=request.metadata,
            )
        )

    monkeypatch.setattr(
        "brain.cli.sessions.start_background_session", fake_start_background_session
    )
    branched = runner.invoke(
        app,
        [
            "sessions",
            "branch",
            parent.session_id,
            "--from-checkpoint",
            str(checkpoint.checkpoint_id),
            "--goal",
            "Branched goal",
            "--json",
        ],
    )

    assert branched.exit_code == 0
    branch_payload = json.loads(branched.stdout)
    branch_session = branch_payload["session"]
    assert branch_session["parent_session_id"] == parent.session_id
    assert branch_session["branch_source_event_id"] == checkpoint.checkpoint_id
    assert branch_session["branch_resume_cursor"] == "cursor-branch"

    recovered = runner.invoke(
        app,
        ["sessions", "recover", branch_session["session_id"], "--action", "expire", "--json"],
    )

    assert recovered.exit_code == 0
    recover_payload = json.loads(recovered.stdout)
    assert recover_payload["action"] == "expire"
    assert recover_payload["session"]["status"] == "failed"
