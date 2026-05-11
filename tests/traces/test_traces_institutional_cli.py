"""CLI tests for institutional trace read surfaces."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.institutional import MemoryWriteItem, MemoryWriteProposal
from brain.memory import MemoryReviewQueueStore
from brain.obs import DecisionTraceStore
from brain.orchestrator import ApprovalStore
from brain.state import run_migrations

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _seed_institutional_trace(*, session_id: str) -> str:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    store = DecisionTraceStore(settings.paths.db_path)
    return store.record(
        request_id=f"req_{session_id}",
        task_graph_id=f"tg_{session_id}",
        goal="Inspect institutional surfaces",
        status="completed",
        started_at="2026-03-29T10:00:00+00:00",
        ended_at="2026-03-29T10:00:02+00:00",
        latency_ms=2000,
        session_id=session_id,
        metadata={
            "institutional": {
                "mode": "deliberative",
                "run_graph": {
                    "run_graph_id": "rg_trace_cli_1",
                    "task_id": f"tg_{session_id}",
                    "mode": "deliberative",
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
                    "evidence_refs": ["src_1"],
                    "challenge_refs": ["challenge_1"],
                    "verification_refs": ["verify_1"],
                    "uncertainty": ["Need stronger primary evidence."],
                    "contradictions": ["Source A conflicts with Source B."],
                    "reconciliation_status": "pending",
                    "nodes": [
                        {
                            "node_id": "role:planner",
                            "label": "Planner",
                            "kind": "role",
                            "owner_role": "planner",
                            "status": "completed",
                            "detail": {},
                        },
                        {
                            "node_id": "role:critic",
                            "label": "Critic",
                            "kind": "role",
                            "owner_role": "critic",
                            "status": "completed",
                            "detail": {},
                        },
                    ],
                    "edges": [
                        {
                            "source": "role:planner",
                            "target": "role:critic",
                            "relationship": "handoff",
                        }
                    ],
                },
                "challenge_report": {
                    "task_id": f"tg_{session_id}",
                    "owner_role": "critic",
                    "decision_right": "challenge",
                    "issues": [
                        {
                            "severity": "high",
                            "type": "missing_evidence",
                            "description": "Missing primary citation for the final claim.",
                            "affected_claims": ["final_claim"],
                            "recommended_fix": "Add a primary source before final output.",
                        }
                    ],
                },
                "policy_decisions": [
                    {
                        "task_id": f"tg_{session_id}",
                        "action": "tool_call",
                        "status": "require_approval",
                        "reason": "Side effect needs approval.",
                        "constraints": ["approval_gate:MEMORY_WRITE_PROPOSAL", "tool:write_memory"],
                        "owner_role": "policy_guard",
                        "decision_right": "approve",
                    },
                    {
                        "task_id": f"tg_{session_id}",
                        "action": "web_search",
                        "status": "allow",
                        "reason": "Read-only retrieval is permitted.",
                        "constraints": ["tool:web_search"],
                        "owner_role": "policy_guard",
                        "decision_right": "approve",
                    },
                ],
            }
        },
    )


def _seed_trace_linked_memory_review(trace_id: str) -> str:
    settings = get_settings()
    store = MemoryReviewQueueStore(settings.paths.db_path)
    proposal = store.enqueue(
        MemoryWriteProposal(
            task_id=f"task_for_{trace_id}",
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
        surface="traces_test",
    )
    return proposal.proposal_id


def _seed_trace_linked_approvals(trace_id: str, *, task_graph_id: str, proposal_id: str) -> None:
    settings = get_settings()
    store = ApprovalStore(settings.paths.db_path)
    store.record_decision(
        subject_id=task_graph_id,
        gate_id="GATE_POLICY_REVIEW",
        decision="approved",
        approver="policy_admin",
        rationale="Approved after reviewing the task-level gate.",
        metadata={"trace_id": trace_id, "source": "task_graph"},
    )
    store.record_decision(
        subject_id=proposal_id,
        gate_id="MEMORY_WRITE_PROPOSAL",
        decision="approved",
        approver="memory_admin",
        rationale="Approved durable institutional write.",
        metadata={"trace_id": trace_id, "source": "memory_review"},
    )


def test_traces_run_graph_reads_persisted_institutional_artifact(test_env) -> None:
    _ = test_env
    trace_id = _seed_institutional_trace(session_id="sess_inst_run_graph_1")

    result = runner.invoke(app, ["traces", "run-graph", trace_id, "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["trace_id"] == trace_id
    assert payload["run_graph"]["nodes"][0]["owner_role"] == "planner"
    assert payload["run_graph"]["reconciliation_status"] == "pending"


def test_traces_challenges_resolves_latest_trace_from_session(test_env) -> None:
    _ = test_env
    trace_id = _seed_institutional_trace(session_id="sess_inst_challenges_1")

    result = runner.invoke(
        app,
        ["traces", "challenges", "--session-id", "sess_inst_challenges_1", "--json"],
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["trace_id"] == trace_id
    assert payload["issue_count"] == 1
    assert payload["challenge_report"]["issues"][0]["type"] == "missing_evidence"


def test_traces_memory_proposals_reads_queue_entries_for_trace(test_env) -> None:
    _ = test_env
    trace_id = _seed_institutional_trace(session_id="sess_inst_mem_props_1")
    proposal_id = _seed_trace_linked_memory_review(trace_id)

    result = runner.invoke(app, ["traces", "memory-proposals", trace_id, "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["trace_id"] == trace_id
    assert payload["count"] == 1
    assert payload["proposals"][0]["proposal_id"] == proposal_id
    assert payload["proposals"][0]["source_trace_id"] == trace_id


def test_traces_policy_decisions_filters_by_status(test_env) -> None:
    _ = test_env
    trace_id = _seed_institutional_trace(session_id="sess_inst_policy_1")

    result = runner.invoke(
        app,
        ["traces", "policy-decisions", trace_id, "--status", "require_approval", "--json"],
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["trace_id"] == trace_id
    assert payload["count"] == 1
    assert payload["policy_decisions"][0]["status"] == "require_approval"
    assert payload["policy_decisions"][0]["constraints"][0] == "approval_gate:MEMORY_WRITE_PROPOSAL"


def test_traces_approvals_joins_task_and_memory_review_records(test_env) -> None:
    _ = test_env
    trace_id = _seed_institutional_trace(session_id="sess_inst_approvals_1")
    proposal_id = _seed_trace_linked_memory_review(trace_id)
    _seed_trace_linked_approvals(
        trace_id,
        task_graph_id="tg_sess_inst_approvals_1",
        proposal_id=proposal_id,
    )

    result = runner.invoke(app, ["traces", "approvals", trace_id, "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["trace_id"] == trace_id
    assert payload["count"] == 2
    source_kinds = {str(row.get("source_kind", "")) for row in payload["approvals"]}
    assert source_kinds == {"task_graph", "memory_review_proposal"}


def test_traces_institutional_summary_combines_artifacts(test_env) -> None:
    _ = test_env
    trace_id = _seed_institutional_trace(session_id="sess_inst_summary_1")
    proposal_id = _seed_trace_linked_memory_review(trace_id)
    _seed_trace_linked_approvals(
        trace_id,
        task_graph_id="tg_sess_inst_summary_1",
        proposal_id=proposal_id,
    )

    result = runner.invoke(app, ["traces", "institutional-summary", trace_id, "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["trace_id"] == trace_id
    assert payload["counts"]["run_graph_nodes"] == 2
    assert payload["counts"]["challenge_issues"] == 1
    assert payload["counts"]["policy_decisions"] == 2
    assert payload["counts"]["approvals"] == 2
    assert payload["counts"]["memory_proposals"] == 1
    assert payload["institutional"]["run_graph"]["approval_gate"] == "MEMORY_WRITE_PROPOSAL"


def test_traces_show_can_inline_institutional_summary_json(test_env) -> None:
    _ = test_env
    trace_id = _seed_institutional_trace(session_id="sess_inst_show_summary_1")
    proposal_id = _seed_trace_linked_memory_review(trace_id)
    _seed_trace_linked_approvals(
        trace_id,
        task_graph_id="tg_sess_inst_show_summary_1",
        proposal_id=proposal_id,
    )

    result = runner.invoke(
        app,
        ["traces", "show", trace_id, "--institutional-summary", "--json"],
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["trace_id"] == trace_id
    assert payload["institutional_summary"]["counts"]["approvals"] == 2
    assert payload["institutional_summary"]["counts"]["memory_proposals"] == 1


def test_traces_show_can_resolve_governed_trace_from_session_json(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    store = DecisionTraceStore(settings.paths.db_path)
    governed_trace_id = _seed_institutional_trace(session_id="sess_inst_show_filter_1")
    store.record(
        request_id="req_sess_inst_show_filter_plain_1",
        task_graph_id="tg_sess_inst_show_filter_plain_1",
        goal="plain show filter trace",
        status="completed",
        started_at="2026-03-29T11:00:00+00:00",
        ended_at="2026-03-29T11:00:02+00:00",
        latency_ms=2000,
        session_id="sess_inst_show_filter_1",
    )

    result = runner.invoke(
        app,
        [
            "traces",
            "show",
            "--session-id",
            "sess_inst_show_filter_1",
            "--governed",
            "--institutional-mode",
            "deliberative",
            "--json",
        ],
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["trace_id"] == governed_trace_id

    text_result = runner.invoke(
        app,
        [
            "traces",
            "show",
            "--session-id",
            "sess_inst_show_filter_1",
            "--governed",
            "--institutional-mode",
            "deliberative",
        ],
    )
    assert text_result.exit_code == 0
    assert "Filters:" in text_result.stdout
    assert "governed=yes" in text_result.stdout
    assert "institutional_mode=deliberative" in text_result.stdout


def test_traces_institutional_summary_prints_active_filters(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    store = DecisionTraceStore(settings.paths.db_path)
    _seed_institutional_trace(session_id="sess_inst_summary_filter_1")
    store.record(
        request_id="req_sess_inst_summary_filter_plain_1",
        task_graph_id="tg_sess_inst_summary_filter_plain_1",
        goal="plain institutional summary filter trace",
        status="completed",
        started_at="2026-03-29T11:00:00+00:00",
        ended_at="2026-03-29T11:00:02+00:00",
        latency_ms=2000,
        session_id="sess_inst_summary_filter_1",
    )

    result = runner.invoke(
        app,
        [
            "traces",
            "institutional-summary",
            "--session-id",
            "sess_inst_summary_filter_1",
            "--governed",
            "--institutional-mode",
            "deliberative",
        ],
    )

    assert result.exit_code == 0
    assert "Filters:" in result.stdout
    assert "governed=yes" in result.stdout
    assert "institutional_mode=deliberative" in result.stdout


def test_remaining_trace_audit_surfaces_print_active_filters(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    store = DecisionTraceStore(settings.paths.db_path)
    trace_id = _seed_institutional_trace(session_id="sess_inst_surface_filters_1")
    proposal_id = _seed_trace_linked_memory_review(trace_id)
    _seed_trace_linked_approvals(
        trace_id,
        task_graph_id="tg_sess_inst_surface_filters_1",
        proposal_id=proposal_id,
    )
    store.record(
        request_id="req_sess_inst_surface_filters_plain_1",
        task_graph_id="tg_sess_inst_surface_filters_plain_1",
        goal="plain surface filter trace",
        status="completed",
        started_at="2026-03-29T11:00:00+00:00",
        ended_at="2026-03-29T11:00:02+00:00",
        latency_ms=2000,
        session_id="sess_inst_surface_filters_1",
    )

    commands = [
        ["traces", "run-graph", "--session-id", "sess_inst_surface_filters_1"],
        ["traces", "challenges", "--session-id", "sess_inst_surface_filters_1"],
        ["traces", "memory-proposals", "--session-id", "sess_inst_surface_filters_1"],
        [
            "traces",
            "policy-decisions",
            "--session-id",
            "sess_inst_surface_filters_1",
            "--status",
            "require_approval",
        ],
        ["traces", "approvals", "--session-id", "sess_inst_surface_filters_1"],
    ]

    for command in commands:
        result = runner.invoke(
            app,
            [
                *command,
                "--governed",
                "--institutional-mode",
                "deliberative",
            ],
        )
        assert result.exit_code == 0
        assert "Filters:" in result.stdout
        assert "governed=yes" in result.stdout
        assert "institutional_mode=deliberative" in result.stdout
