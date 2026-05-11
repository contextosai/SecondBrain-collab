from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


class _NullEventLog:
    def log_action(self, *args, **kwargs) -> None:
        return None


class _NullStack:
    def get_handler(self, _layer_id):
        return None


def test_today_no_llm_renders_work_graph_priorities(test_env):
    with (
        patch("brain.cli.today_cmd._build_stack", return_value=_NullStack()),
        patch("brain.cli.today_cmd.get_event_log", return_value=_NullEventLog()),
        patch(
            "brain.cli.today_cmd.gather_operator_context_snapshot",
            return_value={
                "project_summaries": [{"project_id": "proj_alpha", "name": "Alpha"}],
                "commitments": [],
                "scheduled_tasks": [],
                "recent_meetings": [],
                "upcoming_events": [],
                "pending_governed_actions": [],
                "pending_draft_sends": [],
                "pending_commitment_reminders": [],
                "recent_denied_actions": [],
                "stale_commitments": [],
                "dormant_projects": [],
                "decision_watchlist": [],
                "gmail_unread": 0,
            },
        ),
        patch(
            "brain.cli.today_cmd.build_ops_snapshot_payload",
            return_value={
                "work_graph": {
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
                            "title": "Send launch reminder",
                            "score": 90,
                            "why": "approval pending",
                        }
                    ],
                }
            },
        ),
        patch("brain.cli.today_cmd.suggest_next_steps", return_value=[]),
    ):
        result = runner.invoke(app, ["today", "--no-llm"])

    assert result.exit_code == 0, result.stdout
    assert "WORK GRAPH PRIORITIES" in result.stdout
    assert "conversations:1" in result.stdout
    assert "conversation_followthrough:1" in result.stdout
    assert "meeting_followthrough:1" in result.stdout
    assert "conversation_commitments:1" in result.stdout
    assert "drafts:1" in result.stdout
    assert "inbox_threads:1" in result.stdout
    assert "waiting_on:1" in result.stdout
    assert "approval  Send launch reminder" in result.stdout


def test_today_no_llm_renders_people_focus_and_inbox_reply_loops(test_env):
    with (
        patch("brain.cli.today_cmd._build_stack", return_value=_NullStack()),
        patch("brain.cli.today_cmd.get_event_log", return_value=_NullEventLog()),
        patch(
            "brain.cli.today_cmd.gather_operator_context_snapshot",
            return_value={
                "project_summaries": [],
                "commitments": [],
                "scheduled_tasks": [],
                "recent_meetings": [],
                "upcoming_events": [],
                "pending_governed_actions": [],
                "pending_draft_sends": [],
                "pending_commitment_reminders": [],
                "recent_denied_actions": [],
                "stale_commitments": [],
                "dormant_projects": [],
                "decision_watchlist": [],
                "gmail_unread": 1,
            },
        ),
        patch(
            "brain.cli.today_cmd.build_ops_snapshot_payload",
            return_value={
                "work_graph": {
                    "summary": {
                        "active_project_count": 0,
                        "open_commitment_count": 0,
                        "open_task_count": 0,
                        "pending_approval_count": 0,
                        "conversation_count": 1,
                        "conversation_followthrough_count": 0,
                        "conversation_commitment_count": 1,
                        "active_draft_count": 1,
                        "inbox_thread_count": 1,
                        "open_loop_count": 0,
                        "waiting_on_count": 1,
                    },
                    "top_items": [
                        {
                            "entity_type": "inbox_thread",
                            "title": "Customer follow-up",
                            "score": 66,
                            "why": "unread inbox thread is waiting for a reply",
                        }
                    ],
                    "people_focus": [
                        {
                            "display_name": "Alice",
                            "score": 14,
                            "reason_summary": "unread inbox thread is waiting for a reply",
                        }
                    ],
                    "inbox_threads": [
                        {
                            "subject": "Customer follow-up",
                            "from": "alice@example.com",
                            "waiting_state": "needs_reply",
                        }
                    ],
                    "active_drafts": [
                        {
                            "subject": "Reply to Alice",
                            "to": "alice@example.com",
                            "source_type": "inbox_reply_draft",
                        }
                    ],
                    "active_conversations": [
                        {
                            "conversation_id": "email_thread_thr_1",
                            "title": "Customer follow-up",
                            "participant_display_name": "Alice",
                            "waiting_state": "needs_reply",
                            "derived_commitments": [
                                {
                                    "title": "I'll send the detailed plan by Friday",
                                    "due_hint": "by Friday",
                                }
                            ],
                        }
                    ],
                }
            },
        ),
        patch("brain.cli.today_cmd.suggest_next_steps", return_value=[]),
    ):
        result = runner.invoke(app, ["today", "--no-llm"])

    assert result.exit_code == 0, result.stdout
    assert "PEOPLE FOCUS (1)" in result.stdout
    assert "Alice  score:14" in result.stdout
    assert "INBOX REPLY LOOPS (1)" in result.stdout
    assert "Customer follow-up  from:alice@example.com  state:needs_reply" in result.stdout
    assert "ACTIVE DRAFTS (1)" in result.stdout
    assert "Reply to Alice  to:alice@example.com  type:inbox_reply_draft" in result.stdout
    assert "ACTIVE CONVERSATIONS (1)" in result.stdout
    assert "Customer follow-up  with:Alice  state:needs_reply" in result.stdout
    assert "commitment:I'll send the detailed plan by Friday due:by Friday" in result.stdout


def test_today_json_includes_top_level_work_graph(test_env):
    with (
        patch("brain.cli.today_cmd._build_stack", return_value=_NullStack()),
        patch("brain.cli.today_cmd.get_event_log", return_value=_NullEventLog()),
        patch(
            "brain.cli.today_cmd.gather_operator_context_snapshot",
            return_value={
                "project_summaries": [],
                "commitments": [],
                "scheduled_tasks": [],
                "recent_meetings": [],
                "upcoming_events": [],
                "pending_governed_actions": [],
                "pending_draft_sends": [],
                "pending_commitment_reminders": [],
                "recent_denied_actions": [],
                "stale_commitments": [],
                "dormant_projects": [],
                "decision_watchlist": [],
                "gmail_unread": 0,
            },
        ),
        patch(
            "brain.cli.today_cmd.build_ops_snapshot_payload",
            return_value={
                "work_graph": {
                    "summary": {"active_project_count": 0, "open_loop_count": 1},
                    "top_items": [
                        {
                            "entity_type": "open_loop",
                            "title": "Clarify launch messaging",
                            "score": 44,
                            "why": "open loop in vault",
                        }
                    ],
                }
            },
        ),
    ):
        result = runner.invoke(app, ["today", "--json"])

    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["work_graph"]["summary"]["open_loop_count"] == 1
    assert payload["operator_snapshot"]["work_graph"]["top_items"][0]["entity_type"] == "open_loop"
