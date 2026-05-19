"""Tests for Antahkarana-powered workflow commands: today, decide, reflect.

Tests exercise the gathering, deterministic rendering, and apply logic
without requiring an LLM provider.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from brain.antahkarana.db import ensure_schema
from brain.cli import app
from brain.connectors.gcal import CalendarEvent
from brain.providers.base import ProviderResult

pytestmark = [pytest.mark.integration]


@pytest.fixture
def tmp_db(tmp_path):
    db = str(tmp_path / "workflows_test.db")
    ensure_schema(db)
    return db


@pytest.fixture
def stack(tmp_db):
    from brain.antahkarana.builder import build_stack

    return build_stack(tmp_db)


# ═══════════════════════════════════════════════════════════════════════════
# sb today
# ═══════════════════════════════════════════════════════════════════════════


class TestTodayGather:
    def test_gather_returns_dict(self, stack):
        from brain.cli.today_cmd import _gather

        ctx = _gather(stack)
        assert isinstance(ctx, dict)
        assert "gathered_at" in ctx

    def test_gather_has_identity(self, stack):
        from brain.cli.today_cmd import _gather

        ctx = _gather(stack)
        assert "identity" in ctx
        assert "roles" in ctx["identity"]

    def test_gather_has_memory_health(self, stack):
        from brain.cli.today_cmd import _gather

        ctx = _gather(stack)
        assert "memory_health" in ctx
        assert "total" in ctx["memory_health"]

    def test_gather_has_karma(self, stack):
        from brain.cli.today_cmd import _gather

        ctx = _gather(stack)
        assert "pending_actions" in ctx
        assert "recent_lessons" in ctx

    def test_gather_has_goals(self, stack):
        from brain.cli.today_cmd import _gather

        ctx = _gather(stack)
        assert "active_goals" in ctx

    def test_gather_includes_project_continuity(self, stack, monkeypatch):
        from brain.cli.today_cmd import _gather

        monkeypatch.setattr(
            "brain.cli.today_cmd._project_briefing_rows",
            lambda limit=5: (
                [
                    {
                        "project_id": "proj_alpha",
                        "name": "Alpha",
                        "priority": "high",
                        "status": "active",
                        "deadline": "2026-03-10",
                        "open_task_count": 2,
                        "decision_count": 1,
                        "latest_meeting_title": "Alpha Sync",
                        "latest_meeting_date": "2026-03-04",
                    }
                ],
                [
                    {
                        "commitment_id": "com_1",
                        "task_id": "task_1",
                        "title": "Prepare checklist",
                        "status": "pending",
                        "priority": "high",
                        "due_date": "2026-03-10",
                        "project_id": "proj_alpha",
                        "owner": "alice",
                    }
                ],
            ),
        )
        monkeypatch.setattr(
            "brain.cli.today_cmd._recent_meeting_rows",
            lambda limit=5: [
                {
                    "record_id": "rec_1",
                    "meeting_title": "Alpha Sync",
                    "meeting_date": "2026-03-04",
                    "project": "Alpha",
                    "project_id": "proj_alpha",
                    "decision_count": 1,
                    "action_count": 2,
                    "question_count": 1,
                    "followup_artifact": "/tmp/followups.md",
                }
            ],
        )

        ctx = _gather(stack)
        assert "commitments" in ctx
        assert "scheduled_tasks" in ctx
        assert "project_summaries" in ctx
        assert "recent_meetings" in ctx
        assert "stale_commitments" in ctx
        assert "dormant_projects" in ctx
        assert "decision_watchlist" in ctx
        assert ctx["project_summaries"][0]["name"] == "Alpha"
        assert ctx["stale_commitments"][0]["commitment_id"] == "com_1"
        assert ctx["dormant_projects"][0]["project_id"] == "proj_alpha"

    def test_gather_includes_pending_governed_actions(self, stack, monkeypatch):
        from brain.cli.today_cmd import _gather

        monkeypatch.setattr(
            "brain.cli.today_cmd._project_briefing_rows",
            lambda limit=5: ([], []),
        )
        monkeypatch.setattr("brain.cli.today_cmd._recent_meeting_rows", lambda limit=5: [])
        monkeypatch.setattr(
            "brain.cli._operator_context.GovernedActionStore",
            lambda db_path: SimpleNamespace(
                list_actions=lambda **kwargs: (
                    [
                        {
                            "action_id": "act_1",
                            "action_type": "commitment_reminder",
                            "title": "Send reminder for commitment 'Prepare checklist'",
                            "target": "alice",
                            "approval_status": "pending",
                            "source_type": "commitment_reminder",
                            "source_ref": "com_1",
                            "metadata": {
                                "commitment_id": "com_1",
                                "commitment_title": "Prepare checklist",
                            },
                        }
                    ]
                    if kwargs.get("status") == "pending_approval"
                    else [
                        {
                            "action_id": "act_2",
                            "action_type": "commitment_reminder",
                            "title": "Send reminder for commitment 'Prepare checklist'",
                            "target": "alice",
                            "approval_status": "denied",
                            "source_type": "commitment_reminder",
                            "source_ref": "com_1",
                            "metadata": {
                                "commitment_id": "com_1",
                                "commitment_title": "Prepare checklist",
                            },
                        }
                    ]
                )
            ),
        )

        ctx = _gather(stack)
        assert "pending_governed_actions" in ctx
        assert ctx["pending_governed_actions"][0]["action_type"] == "commitment_reminder"
        assert ctx["pending_commitment_reminders"][0]["action_id"] == "act_1"
        assert ctx["recent_denied_actions"][0]["action_id"] == "act_2"

    def test_gather_includes_connector_snapshot(self, stack, monkeypatch):
        from brain.cli.today_cmd import _gather
        from brain.connectors.gmail import GmailMessage

        class FakeGmail:
            def list_messages(self, max_results: int, query: str):
                assert max_results == 10
                assert query == "is:unread"
                return [{"id": "msg_1"}, {"id": "msg_2"}]

            def get_message(self, message_id: str):
                return GmailMessage(
                    id=message_id,
                    thread_id=f"thr_{message_id}",
                    subject="Customer Review",
                    sender="alice@example.com",
                    recipient="me@example.com",
                    date="2026-04-09T09:00:00Z",
                    snippet="Need confirmation on the rollout plan.",
                    body_text="Need confirmation on the rollout plan.",
                    labels=["INBOX", "UNREAD"],
                )

        class FakeGCal:
            def list_events(self, days_ahead: int, max_results: int):
                assert days_ahead == 1
                assert max_results == 5
                return [
                    CalendarEvent(
                        id="evt_1",
                        summary="Customer Review",
                        description="Prep",
                        start="2026-04-10T09:00:00Z",
                        end="2026-04-10T09:30:00Z",
                        location="Zoom",
                        attendees=["alice@example.com"],
                        calendar_id="primary",
                        html_link="",
                    )
                ]

        monkeypatch.setattr(
            "brain.cli.today_cmd.get_settings",
            lambda: SimpleNamespace(
                connectors=SimpleNamespace(
                    gmail=SimpleNamespace(enabled=True),
                    gcal=SimpleNamespace(enabled=True),
                    linear=SimpleNamespace(api_key_env="LINEAR_API_KEY"),
                    asana=SimpleNamespace(pat_env="ASANA_PAT"),
                ),
                paths=SimpleNamespace(
                    antahkarana_db_path=":memory:",
                ),
            ),
        )
        monkeypatch.setattr(
            "brain.connectors.gmail.GmailConnector.from_settings",
            lambda settings: FakeGmail(),
        )
        monkeypatch.setattr(
            "brain.connectors.gcal.GCalConnector.from_settings",
            lambda settings: FakeGCal(),
        )
        monkeypatch.setattr("brain.cli.today_cmd._project_briefing_rows", lambda limit=5: ([], []))
        monkeypatch.setattr("brain.cli.today_cmd._recent_meeting_rows", lambda limit=5: [])

        ctx = _gather(stack)
        assert ctx["gmail_unread"] == 2
        assert ctx["upcoming_events"][0]["summary"] == "Customer Review"

    def test_today_json_includes_operator_snapshot(self, monkeypatch):
        monkeypatch.setattr("brain.cli.today_cmd._build_stack", lambda: object())
        # ``today_cmd`` calls ``_gather(stack, provider=provider)`` after the
        # LLM-provider lookup landed — keep the mock signature aligned so the
        # test exercises today_cmd's real call path.
        monkeypatch.setattr(
            "brain.cli.today_cmd._gather",
            lambda stack, *, provider=None: {
                "identity": {"name": "Alice", "themes": []},
                "gmail_unread": 2,
                "upcoming_events": [
                    {"summary": "Customer Review", "start": "2026-04-10T09:00:00Z"}
                ],
                "project_summaries": [{"project_id": "proj_alpha", "name": "Alpha"}],
                "commitments": [
                    {"commitment_id": "com_1", "title": "Prepare checklist", "owner": "alice"}
                ],
            },
        )
        monkeypatch.setattr(
            "brain.cli.today_cmd.build_ops_snapshot_payload",
            lambda *, operator_context=None: {
                "readiness": {"recent_session_count": 3},
                "operator_context": operator_context or {},
                "recommended_actions": [
                    {
                        "why": "Next calendar event is coming up",
                        "command": 'sb meeting prep "Customer Review"',
                    }
                ],
            },
        )

        result = CliRunner().invoke(app, ["today", "--json"])

        assert result.exit_code == 0, result.stdout
        payload = json.loads(result.stdout)
        assert payload["gmail_unread"] == 2
        assert "operator_snapshot" in payload
        assert payload["operator_snapshot"]["readiness"]["recent_session_count"] == 3
        assert payload["operator_snapshot"]["operator_context"]["gmail_unread"] == 2
        assert (
            payload["operator_snapshot"]["operator_context"]["commitments"][0]["commitment_id"]
            == "com_1"
        )

    def test_recommendations_prioritize_stale_commitments_before_projects(self):
        from brain.cli._operator_recommendations import recommendation_rows

        rows = recommendation_rows(
            {
                "stale_commitments": [
                    {
                        "commitment_id": "com_1",
                        "title": "Prepare checklist",
                        "days_overdue": 8,
                    }
                ],
                "dormant_projects": [
                    {
                        "project_id": "proj_alpha",
                        "name": "Alpha",
                    }
                ],
                "project_summaries": [{"project_id": "proj_alpha", "name": "Alpha"}],
            }
        )

        assert rows[0][1] == "sb proactivity review"
        assert rows[1][1] == "sb commitments list --status open"

    def test_recommendations_prefer_work_graph_ranked_items(self):
        from brain.cli._operator_recommendations import recommendation_rows

        rows = recommendation_rows(
            {
                "work_graph": {
                    "top_items": [
                        {
                            "entity_type": "approval",
                            "entity_id": "act_123",
                            "title": "Send launch reminder",
                            "score": 90,
                            "why": "approval pending",
                            "action_type": "commitment_reminder",
                        },
                        {
                            "entity_type": "commitment",
                            "entity_id": "com_123",
                            "title": "Prepare checklist",
                            "score": 80,
                            "why": "commitment is overdue by 3 day(s)",
                        },
                    ]
                },
                "pending_governed_actions": [{"action_id": "act_123"}],
                "stale_commitments": [{"commitment_id": "com_123"}],
            }
        )

        assert rows[0][1] == "sb actions show act_123"
        assert rows[1][1] == "sb commitments show com_123"

    def test_recommendations_route_waiting_on_people_to_identity(self):
        from brain.cli._operator_recommendations import recommendation_rows

        rows = recommendation_rows(
            {
                "work_graph": {
                    "top_items": [
                        {
                            "entity_type": "waiting_on",
                            "entity_id": "person_alice",
                            "person_id": "person_alice",
                            "title": "Alice",
                            "score": 63,
                            "why": "owns overdue commitment 'Prepare checklist'",
                        }
                    ]
                }
            }
        )

        assert rows[0][1] == "sb identity person-show person_alice"

    def test_recommendations_route_draft_followups_to_drafts_show(self):
        from brain.cli._operator_recommendations import recommendation_rows

        rows = recommendation_rows(
            {
                "work_graph": {
                    "top_items": [
                        {
                            "entity_type": "draft_followup",
                            "entity_id": "draft_123",
                            "draft_id": "draft_123",
                            "title": "Re: Customer Review",
                            "score": 64,
                            "why": "reply draft exists but has not been sent",
                        }
                    ]
                }
            }
        )

        assert rows[0][1] == "sb drafts show draft_123"

    def test_recommendations_route_inbox_threads_to_inbox_reply(self):
        from brain.cli._operator_recommendations import recommendation_rows

        rows = recommendation_rows(
            {
                "work_graph": {
                    "top_items": [
                        {
                            "entity_type": "inbox_thread",
                            "entity_id": "thr_1",
                            "message_id": "msg_1",
                            "title": "Customer Review",
                            "score": 66,
                            "why": "unread inbox thread is waiting for a reply",
                        }
                    ]
                }
            }
        )

        assert rows[0][1] == "sb drafts inbox-reply msg_1"

    def test_recommendations_route_conversation_commitments_to_promotion(self):
        from brain.cli._operator_recommendations import recommendation_rows

        rows = recommendation_rows(
            {
                "work_graph": {
                    "top_items": [
                        {
                            "entity_type": "conversation_commitment",
                            "entity_id": "email_thread_thr_1:msg_2:send",
                            "title": "I'll send the updated timeline by Friday",
                            "score": 72,
                            "why": "promised in email thread (by Friday)",
                        }
                    ]
                }
            }
        )

        assert rows[0][1] == "sb inbox promote-commitments"

    def test_recommendations_route_conversation_followthrough_to_commitment_remind(self):
        from brain.cli._operator_recommendations import recommendation_rows

        rows = recommendation_rows(
            {
                "work_graph": {
                    "top_items": [
                        {
                            "entity_type": "conversation_followthrough",
                            "entity_id": "com_123",
                            "commitment_id": "com_123",
                            "title": "Share the updated timeline",
                            "score": 74,
                            "why": "promised in email and due today",
                        }
                    ]
                }
            }
        )

        assert rows[0][1] == "sb commitments remind com_123"

    def test_recommendations_route_meeting_followthrough_to_commitment_remind(self):
        from brain.cli._operator_recommendations import recommendation_rows

        rows = recommendation_rows(
            {
                "work_graph": {
                    "top_items": [
                        {
                            "entity_type": "meeting_followthrough",
                            "entity_id": "com_456",
                            "commitment_id": "com_456",
                            "title": "Finalize launch checklist",
                            "score": 78,
                            "why": "meeting commitment due today",
                        }
                    ]
                }
            }
        )

        assert rows[0][1] == "sb commitments remind com_456"


class TestTodayRender:
    def test_render_deterministic_empty(self, stack):
        from brain.cli.today_cmd import _gather, _render_deterministic

        ctx = _gather(stack)
        output = _render_deterministic(ctx)
        assert isinstance(output, str)
        assert "MEMORY HEALTH" in output

    def test_render_deterministic_with_actions(self):
        from brain.cli.today_cmd import _render_deterministic

        ctx = {
            "identity": {"name": "Alice", "themes": ["engineering"]},
            "pending_actions": [
                {"id": "abc12345", "description": "Review PR #42", "due": None, "source": "karma"}
            ],
            "active_goals": [
                {"title": "Ship v2", "progress": "60%", "priority": 0.9, "deadline": "2026-04-01"}
            ],
            "recent_lessons": [{"action": "deploy", "lesson": "Always check staging first"}],
            "open_regrets": [],
            "memory_health": {
                "total": 50,
                "stale_rate": "5.0%",
                "avg_strength": 0.8,
                "unresolved_tensions": 2,
                "contradiction_rate": "0.040",
            },
        }
        output = _render_deterministic(ctx)
        assert "Good morning, Alice" in output
        assert "Review PR #42" in output
        assert "Ship v2" in output
        assert "Always check staging first" in output

    def test_render_deterministic_with_project_continuity(self):
        from brain.cli.today_cmd import _render_deterministic

        ctx = {
            "identity": {"name": "Alice", "themes": ["engineering"]},
            "pending_actions": [],
            "commitments": [
                {
                    "commitment_id": "com_1",
                    "task_id": "task_1",
                    "title": "Prepare beta checklist",
                    "status": "open",
                    "priority": "high",
                    "due_date": "2026-03-12",
                    "project_id": "proj_beta",
                    "owner": "alice",
                }
            ],
            "active_goals": [],
            "recent_lessons": [],
            "open_regrets": [],
            "memory_health": {
                "total": 10,
                "stale_rate": "0.0%",
                "avg_strength": 0.9,
                "unresolved_tensions": 0,
                "contradiction_rate": "0.000",
            },
            "project_summaries": [
                {
                    "project_id": "proj_beta",
                    "name": "Beta",
                    "priority": "high",
                    "status": "active",
                    "deadline": "2026-03-15",
                    "open_commitment_count": 1,
                    "open_task_count": 1,
                    "decision_count": 2,
                    "latest_meeting_title": "Beta Sync",
                    "latest_meeting_date": "2026-03-03",
                }
            ],
            "recent_meetings": [
                {
                    "record_id": "rec_1",
                    "meeting_title": "Beta Sync",
                    "meeting_date": "2026-03-03",
                    "project": "Beta",
                    "project_id": "proj_beta",
                    "decision_count": 2,
                    "action_count": 3,
                    "question_count": 1,
                    "followup_artifact": "/tmp/followups.md",
                }
            ],
            "decision_watchlist": [
                {
                    "decision_id": "dec_1",
                    "title": "Delay external beta launch",
                    "project": "Beta",
                    "assessment": "at_risk",
                    "stale_commitment_count": 1,
                    "pending_action_count": 0,
                    "denied_action_count": 1,
                }
            ],
        }
        output = _render_deterministic(ctx)
        assert "COMMITMENTS" in output
        assert "Prepare beta checklist" in output
        assert "DECISION WATCHLIST" in output
        assert "Delay external beta launch" in output
        assert "ACTIVE PROJECTS" in output
        assert "Beta Sync" in output
        assert "RECENT MEETING CLOSURES" in output

    def test_render_deterministic_with_pending_approvals(self):
        from brain.cli.today_cmd import _render_deterministic

        ctx = {
            "identity": {"name": "Alice", "themes": []},
            "pending_actions": [],
            "active_goals": [],
            "recent_lessons": [],
            "open_regrets": [],
            "memory_health": {
                "total": 10,
                "stale_rate": "0.0%",
                "avg_strength": 0.9,
                "unresolved_tensions": 0,
                "contradiction_rate": "0.000",
            },
            "pending_governed_actions": [
                {
                    "action_id": "act_1",
                    "action_type": "draft_send",
                    "title": "Send draft 'Status update'",
                    "target": "stakeholders@example.com",
                }
            ],
        }
        output = _render_deterministic(ctx)
        assert "PENDING APPROVALS" in output
        assert "draft_send" in output
        assert "Status update" in output

    def test_render_deterministic_adds_suggested_next_steps(self):
        from brain.cli.today_cmd import _render_deterministic

        ctx = {
            "identity": {"name": "Alice", "themes": []},
            "pending_actions": [],
            "active_goals": [],
            "recent_lessons": [],
            "open_regrets": [],
            "memory_health": {
                "total": 10,
                "stale_rate": "0.0%",
                "avg_strength": 0.9,
                "unresolved_tensions": 0,
                "contradiction_rate": "0.000",
            },
            "gmail_unread": 3,
            "upcoming_events": [
                {
                    "id": "evt_1",
                    "summary": "Customer Review",
                    "start": "2026-04-10T09:00:00Z",
                    "location": "Zoom",
                    "attendee_count": 2,
                    "calendar_id": "primary",
                }
            ],
            "project_summaries": [
                {
                    "project_id": "proj_beta",
                    "name": "Beta",
                    "priority": "high",
                    "status": "active",
                    "deadline": None,
                    "open_task_count": 2,
                    "decision_count": 1,
                    "latest_meeting_title": None,
                    "latest_meeting_date": None,
                }
            ],
            "scheduled_tasks": [],
            "recent_meetings": [],
        }
        output = _render_deterministic(ctx)
        assert "UPCOMING MEETINGS" in output
        assert "GMAIL UNREAD: 3" in output
        assert "SUGGESTED NEXT STEPS" in output
        assert 'sb meeting prep "Customer Review"' in output
        assert "sb inbox brief" in output
        assert "sb projects brief proj_beta" in output

    def test_render_no_name(self):
        from brain.cli.today_cmd import _render_deterministic

        ctx = {
            "identity": {"name": "(not set)", "themes": []},
            "pending_actions": [],
            "active_goals": [],
            "recent_lessons": [],
            "open_regrets": [],
            "memory_health": {},
        }
        output = _render_deterministic(ctx)
        assert "Good morning" not in output
        assert "all loops closed" in output

    def test_suggest_next_steps_falls_back_to_capture(self):
        from brain.cli.today_cmd import _suggest_next_steps

        assert _suggest_next_steps({}) == ['sb capture note "Remember this"']

    def test_suggest_next_steps_prioritizes_pending_approvals(self):
        from brain.cli.today_cmd import _suggest_next_steps

        assert (
            _suggest_next_steps(
                {
                    "pending_governed_actions": [
                        {"action_id": "act_1", "action_type": "draft_send"}
                    ],
                    "pending_draft_sends": [{"action_id": "act_1", "action_type": "draft_send"}],
                }
            )[0]
            == "sb drafts approvals"
        )

    def test_suggest_next_steps_includes_decision_retrospective_for_watchlist(self):
        from brain.cli.today_cmd import _suggest_next_steps

        commands = _suggest_next_steps(
            {
                "decision_watchlist": [
                    {
                        "decision_id": "dec_123",
                        "title": "Delay external alpha launch",
                        "assessment": "at_risk",
                    }
                ]
            },
            limit=3,
        )

        assert "sb decisions retrospective dec_123" in commands


# ═══════════════════════════════════════════════════════════════════════════
# sb decide
# ═══════════════════════════════════════════════════════════════════════════


class TestDecideGather:
    def test_gather_decision_context(self, stack):
        from brain.cli.decide_cmd import _gather_decision_context

        ctx = _gather_decision_context(stack, "Should we use Postgres?")
        assert ctx["question"] == "Should we use Postgres?"
        assert "relevant_memories" in ctx
        assert "precedents" in ctx
        assert "active_goals" in ctx
        assert "values" in ctx

    def test_gather_includes_constraints(self, stack):
        from brain.cli.decide_cmd import _gather_decision_context

        ctx = _gather_decision_context(stack, "Any question")
        assert "constraints" in ctx


class TestDecideRender:
    def test_render_deterministic_memo(self):
        from brain.cli.decide_cmd import _render_deterministic_memo

        ctx = {
            "question": "Should we migrate to Postgres?",
            "relevant_memories": [
                {
                    "content": "MySQL had performance issues at scale",
                    "type": "episodic",
                    "importance": 0.8,
                    "strength": 0.9,
                }
            ],
            "related_tensions": [],
            "precedents": [
                {
                    "action": "database migration",
                    "lesson": "Always test with production data",
                    "outcome": "success",
                }
            ],
            "past_regrets": [],
            "active_goals": [{"title": "Scale to 10k users", "priority": 0.9, "progress": "30%"}],
            "values": ["reliability"],
            "constraints": ["budget cap $50k"],
        }
        output = _render_deterministic_memo(ctx)
        assert "Decision" in output
        assert "Recommendation" in output
        assert "Relevant Memories" in output
        assert "Goal Alignment" in output
        assert "Guardrails" in output
        assert "reliability" in output
        assert "budget cap $50k" in output

    def test_render_memo_with_tensions(self):
        from brain.cli.decide_cmd import _render_deterministic_memo

        ctx = {
            "question": "Hire or outsource?",
            "relevant_memories": [],
            "related_tensions": [{"description": "Conflicting budget estimates", "severity": 0.7}],
            "precedents": [],
            "past_regrets": [],
            "active_goals": [],
            "values": [],
            "constraints": [],
        }
        output = _render_deterministic_memo(ctx)
        assert "Risks" in output
        assert "contradiction" in output.lower()

    def test_synthesize_memo_with_simple_provider_signature(self):
        from brain.cli.decide_cmd import _synthesize_memo

        class Provider:
            def generate(self, messages, tools):
                assert messages
                assert tools == []
                return ProviderResult(text="# Decision: Test\n\n## Recommendation\nUse Postgres.")

        text = _synthesize_memo(
            {"question": "Should we use Postgres?", "relevant_memories": []},
            Provider(),
            event_log=None,
        )
        assert "Recommendation" in text


# ═══════════════════════════════════════════════════════════════════════════
# sb reflect
# ═══════════════════════════════════════════════════════════════════════════


class TestReflectGather:
    def test_gather_reflection(self, stack):
        from brain.cli.reflect_cmd import _gather_reflection

        ctx = _gather_reflection(stack, period_days=7)
        assert ctx["period_days"] == 7
        assert "recent_actions" in ctx
        assert "lessons_learned" in ctx
        assert "memory_health" in ctx
        assert "identity" in ctx
        assert "goals" in ctx
        assert "pending_governed_actions" in ctx
        assert "recent_denied_actions" in ctx
        assert "stale_commitments" in ctx


class TestReflectRender:
    def test_render_deterministic_empty(self):
        from brain.cli.reflect_cmd import _render_deterministic

        ctx = {
            "recent_actions": [],
            "lessons_learned": [],
            "open_regrets": [],
            "pending_actions": [],
            "goals": [],
            "memory_health": {},
            "commitments": [],
            "stale_commitments": [],
            "pending_governed_actions": [],
            "recent_denied_actions": [],
            "dormant_projects": [],
        }
        output = _render_deterministic(ctx)
        assert "WHAT HAPPENED" in output

    def test_render_deterministic_full(self):
        from brain.cli.reflect_cmd import _render_deterministic

        ctx = {
            "recent_actions": [
                {
                    "action_id": "abc12345",
                    "type": "decision",
                    "input": "Chose Postgres",
                    "output": "Migration started",
                    "outcome": "success",
                    "confidence": 0.9,
                }
            ],
            "lessons_learned": [
                {"action": "database migration", "lesson": "Test with prod data first"}
            ],
            "open_regrets": [
                {"action": "skipped staging", "lesson": "Caused 2h downtime", "purified": False}
            ],
            "pending_actions": [
                {"id": "def67890", "description": "Write post-mortem", "status": "pending"}
            ],
            "goals": [
                {
                    "title": "Ship v2",
                    "progress": "70%",
                    "priority": 0.9,
                    "deadline": None,
                    "criteria": [],
                }
            ],
            "memory_health": {
                "total": 100,
                "stale_count": 5,
                "stale_rate": "5.0%",
                "avg_strength": 0.75,
                "strength_distribution": {},
                "unresolved_tensions": 1,
                "resolved_tensions": 3,
            },
            "top_tensions": [{"severity": 0.6, "description": "Budget conflict between teams"}],
            "commitments": [
                {
                    "commitment_id": "com_1",
                    "title": "Prepare checklist",
                    "owner": "alice",
                    "due_date": "2026-04-01",
                }
            ],
            "stale_commitments": [
                {
                    "commitment_id": "com_1",
                    "title": "Prepare checklist",
                    "owner": "alice",
                    "due_date": "2026-04-01",
                    "days_overdue": 8,
                }
            ],
            "pending_governed_actions": [
                {
                    "action_id": "act_1",
                    "action_type": "commitment_reminder",
                    "title": "Send reminder for commitment 'Prepare checklist'",
                }
            ],
            "recent_denied_actions": [
                {
                    "action_id": "act_2",
                    "action_type": "commitment_reminder",
                    "title": "Send reminder for commitment 'Prepare checklist'",
                }
            ],
            "dormant_projects": [
                {
                    "project_id": "proj_alpha",
                    "name": "Alpha",
                    "days_since_latest_meeting": 20,
                }
            ],
            "decision_watchlist": [
                {
                    "decision_id": "dec_1",
                    "title": "Delay external alpha launch",
                    "assessment": "at_risk",
                    "stale_commitment_count": 1,
                    "pending_action_count": 0,
                    "denied_action_count": 1,
                }
            ],
        }
        output = _render_deterministic(ctx)
        assert "success=1" in output
        assert "Test with prod data first" in output
        assert "Caused 2h downtime" in output
        assert "Write post-mortem" in output
        assert "Ship v2" in output
        assert "EXECUTION HEALTH" in output
        assert "Stale commitments: 1" in output
        assert "Recent denials: 1" in output
        assert "Dormant projects: 1" in output
        assert "Decision watchlist: 1" in output
        assert "Delay external alpha launch" in output
        assert "CONTRADICTIONS TO RESOLVE" in output
        assert "Budget conflict" in output

    def test_synthesize_reflection_with_simple_provider_signature(self):
        from brain.cli.reflect_cmd import _synthesize_reflection

        class Provider:
            def generate(self, messages, tools):
                assert messages
                assert tools == []
                return ProviderResult(
                    text="## What Happened\nFocused work.\n\n## What Was Learned\nCheck staging first."  # noqa: E501
                )

        text = _synthesize_reflection(
            {"period_days": 3, "recent_actions": []},
            Provider(),
            event_log=None,
        )
        assert "What Happened" in text


class TestReflectApply:
    def test_apply_stores_memory(self, tmp_db):
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.contracts import LayerID
        from brain.cli.reflect_cmd import _apply_reflection

        stack = build_stack(tmp_db)
        ctx = {
            "reflected_at": datetime.now(timezone.utc).isoformat(),
            "period_days": 1,
            "lessons_learned": [
                {"action": "deploy", "lesson": "Always check staging"},
                {"action": "review", "lesson": "Read the diff completely"},
            ],
        }
        applied = _apply_reflection(stack, ctx)
        assert len(applied) == 1
        assert "2 lessons" in applied[0]

        # Verify memory was actually stored
        chitta = stack.get_handler(LayerID.CHITTA)
        memories = chitta.recall("Reflection", top_k=5)
        assert len(memories) >= 1
        assert "Always check staging" in memories[0].content

    def test_apply_no_lessons(self, tmp_db):
        from brain.antahkarana.builder import build_stack
        from brain.cli.reflect_cmd import _apply_reflection

        stack = build_stack(tmp_db)
        ctx = {
            "reflected_at": datetime.now(timezone.utc).isoformat(),
            "period_days": 1,
            "lessons_learned": [],
        }
        applied = _apply_reflection(stack, ctx)
        assert len(applied) == 0


# ═══════════════════════════════════════════════════════════════════════════
# Cross-workflow integration
# ═══════════════════════════════════════════════════════════════════════════


class TestWorkflowIntegration:
    def test_today_to_reflect_roundtrip(self, stack, tmp_db):
        """Today gathers context, reflect can use the same stack."""
        from brain.cli.reflect_cmd import _gather_reflection
        from brain.cli.today_cmd import _gather as today_gather

        today_ctx = today_gather(stack)
        reflect_ctx = _gather_reflection(stack, period_days=1)

        # Both should have identity and memory health
        assert "identity" in today_ctx
        assert "identity" in reflect_ctx
        assert "memory_health" in today_ctx
        assert "memory_health" in reflect_ctx

    def test_decide_recalls_stored_memory(self, tmp_db):
        """Memories stored via Chitta appear in decide context."""
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.contracts import LayerID
        from brain.cli.decide_cmd import _gather_decision_context

        stack = build_stack(tmp_db)
        chitta = stack.get_handler(LayerID.CHITTA)
        chitta.store("Postgres handles JSONB natively", "semantic", importance=0.9)

        ctx = _gather_decision_context(stack, "Postgres")
        assert any("JSONB" in m["content"] for m in ctx["relevant_memories"])
