"""Focused chat traces command integration tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from brain.cli import app

from .helpers import decision_trace_store, event_log, initialized_settings, runner

pytestmark = pytest.mark.integration


def _trace_timestamp(offset: timedelta | None = None) -> str:
    ts = datetime.now(timezone.utc)
    if offset is not None:
        ts += offset
    return ts.isoformat()


def _planner_node() -> dict[str, object]:
    return {
        "node_id": "role:planner",
        "label": "Planner",
        "kind": "role",
        "owner_role": "planner",
        "status": "completed",
        "detail": {},
    }


def _missing_evidence_issue(description: str = "Missing primary citation.") -> dict[str, object]:
    return {
        "severity": "high",
        "type": "missing_evidence",
        "description": description,
        "affected_claims": ["claim_1"],
        "recommended_fix": "Add a source.",
    }


def _policy_decision(task_id: str, reason: str) -> dict[str, object]:
    return {
        "task_id": task_id,
        "action": "tool_call",
        "status": "require_approval",
        "reason": reason,
        "constraints": ["approval_gate:MEMORY_WRITE_PROPOSAL"],
        "owner_role": "policy_guard",
        "decision_right": "approve",
    }


def _institutional_metadata(
    task_id: str,
    run_graph_id: str,
    *,
    mode: str = "deliberative",
    surface: str = "chat",
    challenge_issues: list[dict[str, object]] | None = None,
    policy_decisions: list[dict[str, object]] | None = None,
    challenge_refs: list[str] | None = None,
    include_memory_write_proposal: bool = False,
    include_planner_node: bool = False,
) -> dict[str, object]:
    institutional: dict[str, object] = {
        "mode": mode,
        "surface": surface,
        "run_graph": {
            "run_graph_id": run_graph_id,
            "task_id": task_id,
            "mode": mode,
            "owner_role": "orchestrator",
            "approval_gate": "MEMORY_WRITE_PROPOSAL",
            "budget_scope": {
                "max_depth": 2,
                "max_tokens": 12000,
                "max_tool_calls": 8,
                "max_wall_time_sec": 20,
                "memory_write_scope": "proposal_only",
                "allow_external_side_effects": False,
            },
            "evidence_refs": [],
            "challenge_refs": challenge_refs or [],
            "verification_refs": [],
            "uncertainty": [],
            "contradictions": [],
            "reconciliation_status": "pending",
            "nodes": [_planner_node()] if include_planner_node else [],
            "edges": [],
        },
        "challenge_report": {
            "task_id": task_id,
            "owner_role": "critic",
            "decision_right": "challenge",
            "issues": challenge_issues or [],
        },
        "policy_decisions": policy_decisions or [],
    }
    if include_memory_write_proposal:
        institutional["memory_write_proposal"] = {"task_id": task_id, "items": []}
    return {"institutional": institutional}


def _simple_governed_metadata(
    *,
    mode: str = "recursive",
    task_id: str | None = None,
    include_memory_write_proposal: bool = False,
) -> dict[str, object]:
    institutional: dict[str, object] = {
        "mode": mode,
        "run_graph": {"approval_gate": "MEMORY_WRITE_PROPOSAL"},
        "challenge_report": {"issues": []},
        "policy_decisions": [],
    }
    if include_memory_write_proposal:
        proposal: dict[str, object] = {"items": []}
        if task_id is not None:
            proposal["task_id"] = task_id
        institutional["memory_write_proposal"] = proposal
    return {"institutional": institutional}


def _record_trace(
    *,
    request_id: str,
    task_graph_id: str,
    goal: str,
    session_id: str,
    metadata: dict[str, object] | None = None,
    step_results: list[dict[str, object]] | None = None,
    started_offset: timedelta | None = None,
    ended_offset: timedelta | None = None,
    latency_ms: int = 4,
) -> str:
    kwargs: dict[str, object] = {
        "request_id": request_id,
        "task_graph_id": task_graph_id,
        "goal": goal,
        "status": "completed",
        "started_at": _trace_timestamp(started_offset),
        "ended_at": _trace_timestamp(ended_offset if ended_offset is not None else started_offset),
        "latency_ms": latency_ms,
        "session_id": session_id,
    }
    if step_results is not None:
        kwargs["step_results"] = step_results
    if metadata is not None:
        kwargs["metadata"] = metadata
    return decision_trace_store().record(**kwargs)


def _seed_trace_context(
    session_id: str, trace_id: str, event_type: str, *, include_tool_call: bool = False
) -> None:
    log = event_log()
    log.log_event(
        event_type=event_type,
        actor="agent",
        session_id=session_id,
        status="completed",
        trace_id=trace_id,
    )
    log.log_chat_session(session_id, "local", "local", "off")
    if include_tool_call:
        log.log_tool_call(
            session_id=session_id,
            tool_name="open_loops",
            tool_args_json="{}",
            tool_result_json='{"ok": true}',
            status="ok",
            latency_ms=1,
            trace_id=trace_id,
            metadata={"status": "ok"},
        )


def test_chat_traces_tool_calls_subcommand(test_env):
    _ = test_env
    log = event_log()
    log.log_chat_session("trace_tool_session_1", "local", "local", "off")
    log.log_tool_call(
        session_id="trace_tool_session_1",
        tool_name="open_loops",
        tool_args_json="{}",
        tool_result_json='{"ok": true}',
        status="ok",
        latency_ms=1,
        trace_id="trace_tool_session_1:t1",
        metadata={"status": "ok"},
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "trace_tool_session_1"],
        input="/traces tool-calls --session-id trace_tool_session_1 --limit 5\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Tool Calls" in result.stdout
    assert "trace_tool_session_1:t1" in result.stdout


def test_chat_traces_correlation_subcommand(test_env):
    _ = test_env
    trace_id = _record_trace(
        request_id="req_chat_corr_1",
        task_graph_id="tg_chat_corr_1",
        goal="chat correlation test",
        session_id="chat_corr_session_1",
        step_results=[{"step_id": "s1"}],
    )
    _seed_trace_context(
        "chat_corr_session_1", trace_id, "runtime.chat.correlation", include_tool_call=True
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "chat_corr_session_1"],
        input=f"/traces correlation {trace_id}\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Trace Correlation:" in result.stdout
    assert "Correlated Events" in result.stdout
    assert "Correlated Tool Calls" in result.stdout
    assert "Correlation Timeline" in result.stdout


def test_chat_traces_correlation_can_inline_institutional_summary(test_env):
    _ = test_env
    trace_id = _record_trace(
        request_id="req_chat_corr_inst_1",
        task_graph_id="tg_chat_corr_inst_1",
        goal="chat correlation institutional test",
        session_id="chat_corr_inst_1",
        step_results=[{"step_id": "s1"}],
        metadata=_institutional_metadata(
            "tg_chat_corr_inst_1",
            "rg_chat_corr_inst_1",
            include_planner_node=True,
        ),
    )
    event_log().log_event(
        event_type="runtime.chat.correlation.institutional",
        actor="agent",
        session_id="chat_corr_inst_1",
        status="completed",
        trace_id=trace_id,
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "chat_corr_inst_1"],
        input=f"/traces correlation {trace_id} --institutional-summary\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Trace Correlation:" in result.stdout
    assert "Institutional Trace Summary:" in result.stdout
    assert "Approval gate:" in result.stdout


def test_chat_traces_correlation_resolves_from_session(test_env):
    _ = test_env
    trace_id = _record_trace(
        request_id="req_chat_corr_session_1",
        task_graph_id="tg_chat_corr_session_1",
        goal="chat correlation session fallback",
        session_id="chat_corr_session_fallback_1",
        step_results=[{"step_id": "s1"}],
    )
    _seed_trace_context(
        "chat_corr_session_fallback_1", trace_id, "runtime.chat.correlation.fallback"
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "chat_corr_session_fallback_1"],
        input="/traces correlation --session-id chat_corr_session_fallback_1\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Trace Correlation:" in result.stdout
    assert trace_id in result.stdout


def test_chat_traces_correlation_can_resolve_governed_trace_from_session(test_env):
    _ = test_env
    governed_trace_id = _record_trace(
        request_id="req_chat_corr_governed_1",
        task_graph_id="tg_chat_corr_governed_1",
        goal="chat governed correlation fallback",
        session_id="chat_corr_governed_session_1",
        metadata=_simple_governed_metadata(),
        started_offset=-timedelta(minutes=5),
        ended_offset=-timedelta(minutes=5) + timedelta(seconds=1),
    )
    _record_trace(
        request_id="req_chat_corr_plain_1",
        task_graph_id="tg_chat_corr_plain_1",
        goal="chat plain correlation fallback",
        session_id="chat_corr_governed_session_1",
        ended_offset=timedelta(seconds=1),
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "chat_corr_governed_session_1"],
        input=(
            "/traces correlation --session-id chat_corr_governed_session_1 "
            "--governed --institutional-mode recursive\n/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "Trace Correlation:" in result.stdout
    assert governed_trace_id in result.stdout
    assert "Filters:" in result.stdout
    assert "governed=yes" in result.stdout
    assert "institutional_mode=recursive" in result.stdout


def test_chat_traces_ids_subcommand(test_env):
    _ = test_env
    trace_id = _record_trace(
        request_id="req_chat_ids_1",
        task_graph_id="tg_chat_ids_1",
        goal="chat ids test",
        session_id="chat_ids_session_1",
        step_results=[{"step_id": "s1"}],
        metadata=_institutional_metadata(
            "tg_chat_ids_1",
            "rg_chat_ids_1",
            challenge_issues=[_missing_evidence_issue()],
            include_memory_write_proposal=True,
        ),
    )
    _seed_trace_context("chat_ids_session_1", trace_id, "runtime.chat.ids", include_tool_call=True)

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "chat_ids_session_1"],
        input="/traces ids --session-id chat_ids_session_1\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Trace ID Index" in result.stdout
    assert trace_id in result.stdout
    assert "yes" in result.stdout


def test_chat_traces_list_shows_governance_markers(test_env):
    _ = test_env
    _record_trace(
        request_id="req_chat_list_inst_1",
        task_graph_id="tg_chat_list_inst_1",
        goal="chat list governance markers",
        session_id="chat_list_inst_1",
        step_results=[{"step_id": "s1"}],
        metadata=_institutional_metadata(
            "tg_chat_list_inst_1",
            "rg_chat_list_1",
            challenge_issues=[_missing_evidence_issue()],
            include_memory_write_proposal=True,
        ),
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "chat_list_inst_1"],
        input="/traces list --session-id chat_list_inst_1\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Decision Traces" in result.stdout
    assert "yes" in result.stdout


def test_chat_traces_ids_can_filter_governed_mode(test_env):
    _ = test_env
    governed_trace = _record_trace(
        request_id="req_chat_ids_filter_gov_1",
        task_graph_id="tg_chat_ids_filter_gov_1",
        goal="chat ids governed filter",
        session_id="chat_ids_filter_1",
        metadata=_simple_governed_metadata(include_memory_write_proposal=True),
        latency_ms=2,
    )
    _record_trace(
        request_id="req_chat_ids_filter_plain_1",
        task_graph_id="tg_chat_ids_filter_plain_1",
        goal="chat ids plain filter",
        session_id="chat_ids_filter_1",
        latency_ms=2,
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "chat_ids_filter_1"],
        input="/traces ids --session-id chat_ids_filter_1 --governed --institutional-mode recursive\n/exit\n",  # noqa: E501
    )
    assert result.exit_code == 0
    assert "Trace ID Index" in result.stdout
    assert governed_trace in result.stdout


def test_chat_traces_list_can_filter_governed_mode(test_env):
    _ = test_env
    _record_trace(
        request_id="req_chat_list_filter_gov_1",
        task_graph_id="tg_chat_list_filter_gov_1",
        goal="chat list governed filter",
        session_id="chat_list_filter_1",
        metadata=_simple_governed_metadata(include_memory_write_proposal=True),
        latency_ms=2,
    )
    _record_trace(
        request_id="req_chat_list_filter_plain_1",
        task_graph_id="tg_chat_list_filter_plain_1",
        goal="chat list plain filter",
        session_id="chat_list_filter_1",
        latency_ms=2,
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "chat_list_filter_1"],
        input="/traces list --session-id chat_list_filter_1 --governed --institutional-mode recursive\n/exit\n",  # noqa: E501
    )
    assert result.exit_code == 0
    assert "Decision Traces" in result.stdout
    assert "recursive" in result.stdout
    assert "yes" in result.stdout


def test_chat_traces_coverage_subcommand(test_env):
    _ = test_env
    log = event_log()
    log.log_event(
        event_type="runtime.chat.coverage",
        actor="agent",
        status="completed",
        trace_id="trace_chat_cov_1",
    )
    log.log_event(
        event_type="runtime.chat.coverage",
        actor="agent",
        status="completed",
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "chat_cov_session_1"],
        input="/traces coverage --limit-event-types 5\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Trace Coverage" in result.stdout
    assert "Event Coverage by Type" in result.stdout


def test_chat_traces_institutional_summary_subcommand(test_env):
    _ = test_env
    settings = initialized_settings()
    trace_id = _record_trace(
        request_id="req_chat_inst_summary_1",
        task_graph_id="tg_chat_inst_summary_1",
        goal="chat institutional summary test",
        session_id="chat_inst_summary_1",
        metadata=_institutional_metadata(
            "tg_chat_inst_summary_1",
            "rg_chat_summary_1",
            challenge_issues=[
                {
                    "severity": "high",
                    "type": "missing_evidence",
                    "description": "Missing primary citation for the final claim.",
                    "affected_claims": ["final_claim"],
                    "recommended_fix": "Add a primary source before final output.",
                }
            ],
            policy_decisions=[
                _policy_decision(
                    "tg_chat_inst_summary_1",
                    "Side effect needs approval.",
                )
            ],
            challenge_refs=["challenge_1"],
            include_planner_node=True,
        ),
    )

    from brain.institutional import MemoryWriteItem, MemoryWriteProposal
    from brain.memory import MemoryReviewQueueStore
    from brain.orchestrator import ApprovalStore

    review_store = MemoryReviewQueueStore(settings.paths.db_path)
    proposal = review_store.enqueue(
        MemoryWriteProposal(
            task_id="tg_chat_inst_summary_1",
            items=[
                MemoryWriteItem(
                    statement="Escalate durable writes through review queue.",
                    memory_type="institutional",
                    confidence=0.91,
                    provenance=[trace_id],
                    requires_user_approval=True,
                )
            ],
        ),
        source_trace_id=trace_id,
        surface="chat_test",
    )
    approval_store = ApprovalStore(settings.paths.db_path)
    approval_store.record_decision(
        subject_id="tg_chat_inst_summary_1",
        gate_id="GATE_POLICY_REVIEW",
        decision="approved",
        approver="policy_admin",
    )
    approval_store.record_decision(
        subject_id=proposal.proposal_id,
        gate_id="MEMORY_WRITE_PROPOSAL",
        decision="approved",
        approver="memory_admin",
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "chat_inst_summary_1"],
        input=f"/traces institutional-summary {trace_id}\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Institutional Trace Summary:" in result.stdout
    assert "Policy decisions:" in result.stdout
    assert "Memory proposals:" in result.stdout
    assert trace_id in result.stdout


def test_chat_traces_show_can_inline_institutional_summary(test_env):
    _ = test_env
    trace_id = _record_trace(
        request_id="req_chat_show_summary_1",
        task_graph_id="tg_chat_show_summary_1",
        goal="chat inline institutional summary test",
        session_id="chat_show_summary_1",
        metadata=_institutional_metadata(
            "tg_chat_show_summary_1",
            "rg_chat_show_summary_1",
            include_planner_node=True,
        ),
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "chat_show_summary_1"],
        input=f"/traces show {trace_id} --institutional-summary\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Institutional Trace Summary:" in result.stdout
    assert "Approval gate:" in result.stdout
    assert trace_id in result.stdout


def test_chat_traces_show_can_resolve_governed_trace_from_session(test_env):
    _ = test_env
    governed_trace_id = _record_trace(
        request_id="req_chat_show_filter_gov_1",
        task_graph_id="tg_chat_show_filter_gov_1",
        goal="chat show governed fallback",
        session_id="chat_show_filter_1",
        metadata=_simple_governed_metadata(),
        started_offset=-timedelta(minutes=5),
        ended_offset=-timedelta(minutes=5) + timedelta(seconds=1),
    )
    _record_trace(
        request_id="req_chat_show_filter_plain_1",
        task_graph_id="tg_chat_show_filter_plain_1",
        goal="chat show plain fallback",
        session_id="chat_show_filter_1",
        ended_offset=timedelta(seconds=1),
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "chat_show_filter_1"],
        input=(
            "/traces show --session-id chat_show_filter_1 --governed "
            "--institutional-mode recursive --institutional-summary\n/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "Institutional Trace Summary:" in result.stdout
    assert governed_trace_id in result.stdout
    assert "Filters:" in result.stdout
    assert "governed=yes" in result.stdout
    assert "institutional_mode=recursive" in result.stdout
