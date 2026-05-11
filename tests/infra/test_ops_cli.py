from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_ops_snapshot_json_emits_operator_contract(test_env):
    with (
        patch(
            "brain.cli.ops_cmd.readiness_payload",
            return_value={
                "config_path": "/tmp/config.yaml",
                "config_present": True,
                "vault_path": "/tmp/vault",
                "vault_exists": True,
                "vault_doc_count": 12,
                "provider_names": ["openai"],
                "default_provider": {
                    "name": "openai",
                    "status": "configured",
                    "detail": "openai via OPENAI_API_KEY",
                },
                "promoted_knowledge_ready": True,
                "promoted_knowledge_count": 5,
                "context_index_ready": True,
                "context_item_count": 22,
                "recent_session_count": 3,
                "recent_session_ids": ["chat_1"],
                "first_run": False,
            },
        ),
        patch(
            "brain.cli.ops_cmd.gather_operator_context_snapshot",
            return_value={
                "gmail_unread": 2,
                "upcoming_events": [
                    {"summary": "Customer Review", "start": "2026-04-10T09:00:00Z"}
                ],
                "project_summaries": [{"project_id": "proj_alpha", "name": "Alpha"}],
                "stale_commitments": [
                    {
                        "commitment_id": "com_1",
                        "title": "Prepare checklist",
                        "due_date": "2026-04-01",
                        "project_id": "proj_alpha",
                        "owner": "alice",
                        "days_overdue": 8,
                    }
                ],
                "dormant_projects": [
                    {
                        "project_id": "proj_alpha",
                        "name": "Alpha",
                        "open_commitment_count": 2,
                        "latest_meeting_date": "2026-03-20",
                        "days_since_latest_meeting": 20,
                    }
                ],
                "decision_watchlist": [
                    {
                        "decision_id": "dec_1",
                        "title": "Delay external alpha launch",
                        "project": "Alpha",
                        "assessment": "at_risk",
                        "stale_commitment_count": 1,
                        "pending_action_count": 1,
                        "denied_action_count": 0,
                    }
                ],
                "pending_governed_actions": [
                    {
                        "action_id": "act_1",
                        "action_type": "commitment_reminder",
                        "title": "Send reminder for commitment 'Prepare checklist'",
                        "target": "alice",
                        "commitment_id": "com_1",
                        "commitment_title": "Prepare checklist",
                    }
                ],
                "pending_draft_sends": [],
                "pending_commitment_reminders": [
                    {
                        "action_id": "act_1",
                        "action_type": "commitment_reminder",
                        "title": "Send reminder for commitment 'Prepare checklist'",
                        "target": "alice",
                        "commitment_id": "com_1",
                        "commitment_title": "Prepare checklist",
                    }
                ],
                "recent_denied_actions": [
                    {
                        "action_id": "act_2",
                        "action_type": "commitment_reminder",
                        "title": "Send reminder for commitment 'Prepare checklist'",
                        "target": "alice",
                        "commitment_id": "com_1",
                    }
                ],
            },
        ),
        patch(
            "brain.cli.ops_cmd.recommendation_rows",
            return_value=[
                (
                    "1 commitment reminder approval(s) waiting",
                    "sb actions list --status pending_approval --type commitment_reminder",
                ),
                ("Next calendar event is coming up", 'sb meeting prep "Customer Review"'),
                ("2 unread Gmail message(s)", "sb inbox brief"),
            ],
        ),
    ):
        result = runner.invoke(app, ["ops", "snapshot", "--json"])

    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert "generated_at" in payload
    assert payload["readiness"]["vault_doc_count"] == 12
    assert payload["operator_context"]["gmail_unread"] == 2
    assert (
        payload["operator_context"]["pending_governed_actions"][0]["action_type"]
        == "commitment_reminder"
    )
    assert (
        payload["recommended_actions"][0]["command"]
        == "sb actions list --status pending_approval --type commitment_reminder"
    )


def test_ops_snapshot_text_renders_sections(test_env):
    with patch(
        "brain.cli.ops_cmd.build_ops_snapshot_payload",
        return_value={
            "generated_at": "2026-04-09T10:00:00+00:00",
            "readiness": {
                "vault_doc_count": 12,
                "recent_session_count": 3,
                "default_provider": {
                    "status": "configured",
                    "detail": "openai via OPENAI_API_KEY",
                },
                "promoted_knowledge_count": 5,
                "context_item_count": 22,
            },
            "operator_context": {
                "gmail_unread": 2,
                "upcoming_events": [
                    {"summary": "Customer Review", "start": "2026-04-10T09:00:00Z"}
                ],
                "project_summaries": [{"name": "Alpha", "open_task_count": 2, "decision_count": 1}],
                "stale_commitments": [
                    {
                        "commitment_id": "com_1",
                        "title": "Prepare checklist",
                        "due_date": "2026-04-01",
                        "project_id": "proj_alpha",
                        "owner": "alice",
                        "days_overdue": 8,
                    }
                ],
                "dormant_projects": [
                    {
                        "project_id": "proj_alpha",
                        "name": "Alpha",
                        "open_commitment_count": 2,
                        "latest_meeting_date": "2026-03-20",
                        "days_since_latest_meeting": 20,
                    }
                ],
                "decision_watchlist": [
                    {
                        "decision_id": "dec_1",
                        "title": "Delay external alpha launch",
                        "project": "Alpha",
                        "assessment": "at_risk",
                        "stale_commitment_count": 1,
                        "pending_action_count": 1,
                        "denied_action_count": 0,
                    }
                ],
                "pending_governed_actions": [
                    {
                        "action_id": "act_1",
                        "action_type": "commitment_reminder",
                        "title": "Send reminder for commitment 'Prepare checklist'",
                        "target": "alice",
                        "commitment_id": "com_1",
                    }
                ],
                "recent_denied_actions": [
                    {
                        "action_id": "act_2",
                        "action_type": "commitment_reminder",
                        "title": "Send reminder for commitment 'Prepare checklist'",
                        "target": "alice",
                        "commitment_id": "com_1",
                    }
                ],
            },
            "recommended_actions": [
                {
                    "why": "1 commitment reminder approval(s) waiting",
                    "command": "sb actions list --status pending_approval --type commitment_reminder",  # noqa: E501
                }
            ],
            "work_graph": {
                "summary": {
                    "active_project_count": 1,
                    "open_commitment_count": 1,
                    "open_task_count": 2,
                    "pending_approval_count": 1,
                    "conversation_count": 1,
                    "conversation_followthrough_count": 1,
                    "meeting_followthrough_count": 1,
                    "conversation_commitment_count": 1,
                    "active_draft_count": 1,
                    "inbox_thread_count": 1,
                    "open_loop_count": 0,
                    "waiting_on_count": 1,
                },
                "top_items": [
                    {
                        "entity_type": "waiting_on",
                        "title": "alice",
                        "score": 63,
                        "why": "owns overdue commitment 'Prepare checklist'",
                    }
                ],
                "active_drafts": [
                    {
                        "draft_id": "draft_1",
                        "subject": "Re: Customer Review",
                        "to": "alice@example.com",
                        "source_type": "inbox_reply_draft",
                    }
                ],
                "active_conversations": [
                    {
                        "conversation_id": "email_thread_thr_1",
                        "title": "Customer Review",
                        "participant_display_name": "alice",
                        "waiting_state": "needs_reply",
                        "derived_commitments": [
                            {
                                "title": "I'll send the updated timeline by Friday",
                                "due_hint": "by Friday",
                            }
                        ],
                    }
                ],
                "inbox_threads": [
                    {
                        "thread_id": "thr_1",
                        "subject": "Customer Review",
                        "from": "alice@example.com",
                        "waiting_state": "needs_reply",
                    }
                ],
                "people_focus": [
                    {
                        "display_name": "alice",
                        "score": 63,
                        "open_commitment_count": 1,
                        "pending_action_count": 1,
                        "reason_summary": "owns overdue commitment 'Prepare checklist'",
                    }
                ],
            },
        },
    ):
        result = runner.invoke(app, ["ops", "snapshot"])

    assert result.exit_code == 0
    assert "Operator Snapshot" in result.stdout
    assert "Upcoming Events" in result.stdout
    assert "Gmail Unread" in result.stdout
    assert "Projects" in result.stdout
    assert "Stale Commitments" in result.stdout
    assert "Dormant Projects" in result.stdout
    assert "Decision Watchlist" in result.stdout
    assert "Pending Approvals" in result.stdout
    assert "Recent Denials" in result.stdout
    assert "Work Graph" in result.stdout
    assert "conversation_followthrough=1" in result.stdout
    assert "meeting_followthrough=1" in result.stdout
    assert "Active Conversations" in result.stdout
    assert "send the updated timeline by Friday" in result.stdout
    assert "Active Drafts" in result.stdout
    assert "Inbox Threads" in result.stdout
    assert "People Focus" in result.stdout
    assert "Recommended Actions" in result.stdout


def test_ops_work_graph_json_uses_service_payload(test_env):
    class _FakeService:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def snapshot(self, *, operator_context, limit):
            assert limit == 4
            assert operator_context["project_summaries"][0]["name"] == "Alpha"
            return {
                "summary": {
                    "active_project_count": 1,
                    "open_commitment_count": 2,
                    "open_task_count": 1,
                    "pending_approval_count": 1,
                    "conversation_count": 1,
                    "conversation_followthrough_count": 1,
                    "meeting_followthrough_count": 1,
                    "conversation_commitment_count": 1,
                    "active_draft_count": 1,
                    "inbox_thread_count": 1,
                    "open_loop_count": 3,
                    "waiting_on_count": 1,
                },
                "top_items": [
                    {
                        "entity_type": "approval",
                        "entity_id": "act_1",
                        "title": "Send reminder",
                        "score": 90,
                        "why": "approval pending",
                    }
                ],
                "active_drafts": [
                    {
                        "draft_id": "draft_1",
                        "subject": "Re: Customer Review",
                        "to": "alice@example.com",
                        "source_type": "inbox_reply_draft",
                    }
                ],
                "active_conversations": [
                    {
                        "conversation_id": "email_thread_thr_1",
                        "title": "Customer Review",
                        "participant_display_name": "alice",
                        "waiting_state": "needs_reply",
                        "derived_commitments": [
                            {
                                "title": "I'll send the updated timeline by Friday",
                                "due_hint": "by Friday",
                            }
                        ],
                    }
                ],
                "inbox_threads": [
                    {
                        "thread_id": "thr_1",
                        "subject": "Customer Review",
                        "from": "alice@example.com",
                        "waiting_state": "needs_reply",
                    }
                ],
                "people_focus": [
                    {
                        "display_name": "alice",
                        "score": 63,
                        "open_commitment_count": 1,
                        "pending_action_count": 1,
                        "reason_summary": "approval pending",
                    }
                ],
            }

        def sync_graph(self, *, operator_context):
            assert operator_context["project_summaries"][0]["name"] == "Alpha"
            return {"nodes_upserted": 3, "edges_upserted": 2, "graph_nodes": 10, "graph_edges": 8}

    with (
        patch(
            "brain.cli.ops_cmd.gather_operator_context_snapshot",
            return_value={"project_summaries": [{"project_id": "proj_alpha", "name": "Alpha"}]},
        ),
        patch("brain.work_graph.WorkGraphService", _FakeService),
    ):
        result = runner.invoke(app, ["ops", "work-graph", "--limit", "4", "--sync", "--json"])

    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["summary"]["active_project_count"] == 1
    assert payload["top_items"][0]["entity_type"] == "approval"
    assert payload["sync"]["graph_nodes"] == 10
