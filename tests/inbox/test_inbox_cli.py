"""Tests for the inbox briefing CLI."""

from __future__ import annotations
import pytest

import json
from types import SimpleNamespace
from unittest.mock import patch

from typer.testing import CliRunner

from brain.cli import app
from brain.connectors.gcal import CalendarEvent
from brain.connectors.gmail import GmailMessage
from brain.graph.store import ContextGraphStore
from brain.providers.base import ProviderResult

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _settings(*, gmail_enabled: bool = True, gcal_enabled: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        connectors=SimpleNamespace(
            gmail=SimpleNamespace(enabled=gmail_enabled),
            gcal=SimpleNamespace(enabled=gcal_enabled),
        )
    )


def test_inbox_brief_json_combines_gmail_and_calendar(test_env) -> None:
    class FakeGmail:
        def list_messages(self, *, max_results: int, query: str):
            assert max_results == 3
            assert query == "is:unread"
            return [{"id": "msg_1"}]

        def get_message(self, message_id: str) -> GmailMessage:
            assert message_id == "msg_1"
            return GmailMessage(
                id="msg_1",
                thread_id="thr_1",
                subject="Follow up on rollout",
                sender="alice@example.com",
                recipient="me@example.com",
                date="2026-04-09T07:30:00Z",
                snippet="Need your response before the customer call.",
                body_text="Need your response before the customer call.",
                labels=["INBOX", "UNREAD"],
            )

    class FakeGCal:
        def list_events(self, *, days_ahead: int):
            assert days_ahead == 2
            return [
                CalendarEvent(
                    id="evt_1",
                    summary="Customer prep",
                    description="Review latest open issues",
                    start="2026-04-09T10:00:00Z",
                    end="2026-04-09T10:30:00Z",
                    location="Zoom",
                    attendees=["alice@example.com", "bob@example.com"],
                    calendar_id="primary",
                    html_link="https://calendar.example.com/event/evt_1",
                )
            ]

    with (
        patch("brain.cli.inbox_cmd.get_settings", return_value=_settings()),
        patch("brain.connectors.gmail.GmailConnector.from_settings", return_value=FakeGmail()),
        patch("brain.connectors.gcal.GCalConnector.from_settings", return_value=FakeGCal()),
    ):
        result = runner.invoke(app, ["inbox", "brief", "--max-messages", "3", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["summary"]["email_count"] == 1
    assert payload["summary"]["event_count"] == 1
    assert payload["emails"][0]["subject"] == "Follow up on rollout"
    assert payload["emails"][0]["waiting_state"] == "needs_reply"
    assert payload["inbox_threads"][0]["thread_id"] == "thr_1"
    assert payload["events"][0]["summary"] == "Customer prep"
    assert payload["sources"] == [
        {"source": "gmail", "status": "ok", "count": 1},
        {"source": "gcal", "status": "ok", "count": 1},
    ]


def test_inbox_brief_text_renders_sections(test_env) -> None:
    class FakeGmail:
        def list_messages(self, *, max_results: int, query: str):
            return [{"id": "msg_1"}]

        def get_message(self, message_id: str) -> GmailMessage:
            return GmailMessage(
                id="msg_1",
                thread_id="thr_1",
                subject="Budget review",
                sender="finance@example.com",
                recipient="me@example.com",
                date="2026-04-09",
                snippet="Please review before noon.",
                body_text="Please review before noon.",
                labels=["IMPORTANT"],
            )

    class FakeGCal:
        def list_events(self, *, days_ahead: int):
            return [
                CalendarEvent(
                    id="evt_1",
                    summary="Budget sync",
                    description="Discuss deltas",
                    start="2026-04-09T11:00:00Z",
                    end="2026-04-09T11:30:00Z",
                    location="Room 4",
                    attendees=["finance@example.com"],
                    calendar_id="primary",
                    html_link="",
                )
            ]

    with (
        patch("brain.cli.inbox_cmd.get_settings", return_value=_settings()),
        patch("brain.connectors.gmail.GmailConnector.from_settings", return_value=FakeGmail()),
        patch("brain.connectors.gcal.GCalConnector.from_settings", return_value=FakeGCal()),
    ):
        result = runner.invoke(app, ["inbox", "brief"])

    assert result.exit_code == 0
    assert "Inbox Brief" in result.stdout
    assert "Priority Email" in result.stdout
    assert "Budget review" in result.stdout
    assert "needs reply" in result.stdout
    assert "Upcoming Meetings" in result.stdout
    assert "Budget sync" in result.stdout


def test_inbox_brief_uses_thread_history_to_mark_sent_reply(test_env) -> None:
    class FakeGmail:
        def list_messages(self, *, max_results: int, query: str):
            return [{"id": "msg_2"}]

        def get_message(self, message_id: str) -> GmailMessage:
            assert message_id == "msg_2"
            return GmailMessage(
                id="msg_2",
                thread_id="thr_1",
                subject="Customer follow-up",
                sender="Alice <alice@example.com>",
                recipient="me@example.com",
                date="2026-04-09T07:30:00Z",
                snippet="Need your response before the customer call.",
                body_text="Need your response before the customer call.",
                labels=["INBOX", "UNREAD"],
            )

        def get_thread(self, thread_id: str):
            assert thread_id == "thr_1"
            return [
                GmailMessage(
                    id="msg_2",
                    thread_id="thr_1",
                    subject="Customer follow-up",
                    sender="Alice <alice@example.com>",
                    recipient="me@example.com",
                    date="2026-04-09T07:30:00Z",
                    snippet="Need your response before the customer call.",
                    body_text="Need your response before the customer call.",
                    labels=["INBOX", "UNREAD"],
                ),
                GmailMessage(
                    id="msg_3",
                    thread_id="thr_1",
                    subject="Re: Customer follow-up",
                    sender="me@example.com",
                    recipient="alice@example.com",
                    date="2026-04-09T08:00:00Z",
                    snippet="I'll share the updated timeline by Friday.",
                    body_text="I'll share the updated timeline by Friday.",
                    labels=["SENT"],
                ),
            ]

    with (
        patch("brain.cli.inbox_cmd.get_settings", return_value=_settings(gcal_enabled=False)),
        patch("brain.connectors.gmail.GmailConnector.from_settings", return_value=FakeGmail()),
    ):
        result = runner.invoke(app, ["inbox", "brief", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["emails"][0]["waiting_state"] == "sent_reply"
    assert payload["emails"][0]["thread_message_count"] == 2
    assert payload["emails"][0]["latest_direction"] == "outbound"
    assert payload["emails"][0]["participant_addresses"] == ["alice@example.com", "me@example.com"]
    assert payload["emails"][0]["derived_commitment_count"] == 1
    assert payload["emails"][0]["conversation_id"] == "email_thread_thr_1"
    assert (
        "share the updated timeline by friday"
        in payload["emails"][0]["derived_commitments"][0]["title"].lower()
    )


def test_inbox_brief_reports_source_issues(test_env) -> None:
    class BrokenGmail:
        def list_messages(self, *, max_results: int, query: str):
            raise RuntimeError("gmail auth missing")

    with (
        patch("brain.cli.inbox_cmd.get_settings", return_value=_settings(gcal_enabled=False)),
        patch("brain.connectors.gmail.GmailConnector.from_settings", return_value=BrokenGmail()),
    ):
        result = runner.invoke(app, ["inbox", "brief", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["sources"][0]["source"] == "gmail"
    assert payload["sources"][0]["status"] == "error"
    assert "gmail auth missing" in payload["sources"][0]["error"]
    assert payload["sources"][1] == {"source": "gcal", "status": "disabled", "count": 0}


def test_inbox_brief_resolves_people_and_warms_work_graph(test_env) -> None:
    from brain.config import get_settings
    from brain.state import run_migrations

    settings = get_settings()
    settings.shell_exec.cwd_root = test_env["temp_dir"]
    run_migrations(settings.paths.db_path)

    patched_settings = SimpleNamespace(
        paths=settings.paths,
        drafts=settings.drafts,
        shell_exec=settings.shell_exec,
        connectors=SimpleNamespace(
            gmail=SimpleNamespace(enabled=True),
            gcal=SimpleNamespace(enabled=False),
        ),
    )

    class FakeGmail:
        def list_messages(self, *, max_results: int, query: str):
            return [{"id": "msg_1"}]

        def get_message(self, message_id: str) -> GmailMessage:
            return GmailMessage(
                id="msg_1",
                thread_id="thr_1",
                subject="Customer follow-up",
                sender="Alice <alice@example.com>",
                recipient="me@example.com",
                date="2026-04-09T07:30:00Z",
                snippet="Need your response before the customer call.",
                body_text="Need your response before the customer call.",
                labels=["INBOX", "UNREAD"],
            )

    with (
        patch("brain.cli.inbox_cmd.get_settings", return_value=patched_settings),
        patch("brain.connectors.gmail.GmailConnector.from_settings", return_value=FakeGmail()),
    ):
        result = runner.invoke(app, ["inbox", "brief", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["emails"][0]["target_person_id"].startswith("person_")
    assert payload["emails"][0]["target_display_name"]
    assert payload["emails"][0]["target_matched_on"] in {"created_stub", "email", "name"}

    graph = ContextGraphStore(settings.paths.db_path)
    inbox_nodes = graph.query_nodes("type:InboxThread")
    person_nodes = graph.query_nodes("type:Person")
    assert any(row["name"] == "Customer follow-up" for row in inbox_nodes)
    assert any("Alice" in row["name"] or "alice@example.com" in row["name"] for row in person_nodes)


def test_inbox_brief_llm_extraction_can_find_commitments_beyond_regex(test_env) -> None:
    from brain.config import get_settings
    from brain.inbox_state import build_inbox_thread_rows
    from brain.state import run_migrations

    base_settings = get_settings()
    base_settings.shell_exec.cwd_root = test_env["temp_dir"]
    run_migrations(base_settings.paths.db_path)

    settings = SimpleNamespace(
        memory=SimpleNamespace(llm_extraction=True),
        chat=SimpleNamespace(default_provider="openai", default_model=None),
        paths=base_settings.paths,
        drafts=base_settings.drafts,
        shell_exec=base_settings.shell_exec,
        connectors=SimpleNamespace(
            gmail=SimpleNamespace(enabled=True),
            gcal=SimpleNamespace(enabled=False),
        ),
    )

    class FakeGmail:
        def list_messages(self, *, max_results: int, query: str):
            return [{"id": "msg_1"}]

        def get_message(self, message_id: str) -> GmailMessage:
            return GmailMessage(
                id="msg_1",
                thread_id="thr_1",
                subject="Customer follow-up",
                sender="alice@example.com",
                recipient="me@example.com",
                date="2026-04-19T07:30:00Z",
                snippet="Need the rollout details before the call.",
                body_text="Need the rollout details before the call.",
                labels=["INBOX", "UNREAD"],
            )

        def get_thread(self, thread_id: str):
            return [
                self.get_message("msg_1"),
                GmailMessage(
                    id="msg_2",
                    thread_id="thr_1",
                    subject="Re: Customer follow-up",
                    sender="me@example.com",
                    recipient="alice@example.com",
                    date="2026-04-19T08:00:00Z",
                    snippet="Count me in. Timeline lands by 2026-04-21.",
                    body_text="Count me in. Timeline lands by 2026-04-21.",
                    labels=["SENT"],
                ),
            ]

    class FakeProvider:
        def generate(self, messages, tools, tool_choice="none", stream=False, timeout_s=60):
            _ = (messages, tools, tool_choice, stream, timeout_s)
            return ProviderResult(
                text=json.dumps(
                    {
                        "commitments": [
                            {
                                "title": "Timeline lands by 2026-04-21",
                                "due_hint": "by 2026-04-21",
                                "source_message_id": "msg_2",
                                "source_date": "2026-04-19T08:00:00Z",
                                "confidence": 0.86,
                            }
                        ]
                    }
                )
            )

    with (
        patch("brain.connectors.gmail.GmailConnector.from_settings", return_value=FakeGmail()),
        patch("brain.inbox_state._build_inbox_llm_provider", return_value=FakeProvider()),
        patch(
            "brain.inbox_state.build_chat_antahkarana_context",
            return_value=({"confidence": 0.8}, "[Antahkarana]\n- decision: extract_followthrough"),
        ),
    ):
        rows = build_inbox_thread_rows(settings=settings, query="is:unread", max_messages=5)

    assert rows[0]["derived_commitment_mode"] == "llm"
    assert rows[0]["derived_commitments"][0]["title"] == "Timeline lands by 2026-04-21"
    assert rows[0]["derived_commitments"][0]["due_hint"] == "by 2026-04-21"
    assert rows[0]["derived_commitments"][0]["extraction_mode"] == "llm"


def test_inbox_brief_text_renders_queued_send_state(test_env) -> None:
    from brain.actions import GovernedActionStore
    from brain.config import get_settings
    from brain.drafts import DraftManager
    from brain.state import run_migrations

    settings = get_settings()
    run_migrations(settings.paths.db_path)
    manager = DraftManager(
        vault_root=test_env["vault"],
        active_dir=settings.drafts.active_dir,
        sent_dir=settings.drafts.sent_dir,
        expired_dir=settings.drafts.expired_dir,
        expiry_days=settings.drafts.expiry_days,
    )
    draft = manager.create(
        to="alice@example.com",
        subject="Re: Customer follow-up",
        body="I will reply shortly.",
        context="inbox_reply:msg_1",
    )
    GovernedActionStore(settings.paths.db_path).create_action(
        action_type="draft_create",
        title="Create inbox reply draft",
        target="alice@example.com",
        status="drafted",
        approval_status="not_required",
        source_type="inbox_reply_draft",
        source_ref="msg_1",
        result_ref=str(draft.path),
        metadata={
            "draft_id": draft.id,
            "thread_id": "thr_1",
            "message_id": "msg_1",
            "target_person_id": "person_alice",
            "target_display_name": "Alice",
        },
    )
    GovernedActionStore(settings.paths.db_path).create_action(
        action_type="draft_send",
        title="Send inbox reply draft",
        target="alice@example.com",
        status="pending_approval",
        requires_approval=True,
        approval_status="pending",
        source_type="inbox_reply_draft",
        source_ref="msg_1",
        metadata={
            "draft_id": draft.id,
            "thread_id": "thr_1",
            "message_id": "msg_1",
            "target_person_id": "person_alice",
            "target_display_name": "Alice",
        },
    )

    patched_settings = SimpleNamespace(
        paths=settings.paths,
        drafts=settings.drafts,
        shell_exec=settings.shell_exec,
        connectors=SimpleNamespace(
            gmail=SimpleNamespace(enabled=True),
            gcal=SimpleNamespace(enabled=False),
        ),
    )

    class FakeGmail:
        def list_messages(self, *, max_results: int, query: str):
            return [{"id": "msg_1"}]

        def get_message(self, message_id: str) -> GmailMessage:
            return GmailMessage(
                id="msg_1",
                thread_id="thr_1",
                subject="Customer follow-up",
                sender="Alice <alice@example.com>",
                recipient="me@example.com",
                date="2026-04-09",
                snippet="Need your response before the customer call.",
                body_text="Need your response before the customer call.",
                labels=["INBOX", "UNREAD"],
            )

    with (
        patch("brain.cli.inbox_cmd.get_settings", return_value=patched_settings),
        patch("brain.connectors.gmail.GmailConnector.from_settings", return_value=FakeGmail()),
    ):
        result = runner.invoke(app, ["inbox", "brief"])

    assert result.exit_code == 0
    assert "queued" in result.stdout
    assert "send" in result.stdout


def test_inbox_brief_text_renders_thread_summary(test_env) -> None:
    class FakeGmail:
        def list_messages(self, *, max_results: int, query: str):
            return [{"id": "msg_1"}]

        def get_message(self, message_id: str) -> GmailMessage:
            return GmailMessage(
                id="msg_1",
                thread_id="thr_1",
                subject="Customer follow-up",
                sender="Alice <alice@example.com>",
                recipient="me@example.com",
                date="2026-04-09T07:30:00Z",
                snippet="Need your response before the customer call.",
                body_text="Need your response before the customer call.",
                labels=["INBOX", "UNREAD"],
            )

        def get_thread(self, thread_id: str):
            return [
                self.get_message("msg_1"),
                GmailMessage(
                    id="msg_2",
                    thread_id="thr_1",
                    subject="Re: Customer follow-up",
                    sender="me@example.com",
                    recipient="alice@example.com",
                    date="2026-04-09T07:00:00Z",
                    snippet="I'll send the detailed plan by Friday.",
                    body_text="I'll send the detailed plan by Friday.",
                    labels=["SENT"],
                ),
            ]

    with (
        patch("brain.cli.inbox_cmd.get_settings", return_value=_settings(gcal_enabled=False)),
        patch("brain.connectors.gmail.GmailConnector.from_settings", return_value=FakeGmail()),
    ):
        result = runner.invoke(app, ["inbox", "brief"])

    assert result.exit_code == 0
    assert "thread=2" in result.stdout
    assert "latest=inbound" in result.stdout
    assert (
        "send the detailed plan by Friday" in result.stdout
        or "send the detailed plan by friday" in result.stdout.lower()
    )


def test_inbox_promote_commitments_creates_durable_commitment(test_env) -> None:
    from brain.config import get_settings
    from brain.state import run_migrations
    from brain.projects.store import ProjectStore

    settings = get_settings()
    settings.shell_exec.cwd_root = test_env["temp_dir"]
    run_migrations(settings.paths.db_path)

    patched_settings = SimpleNamespace(
        paths=settings.paths,
        drafts=settings.drafts,
        shell_exec=settings.shell_exec,
        connectors=SimpleNamespace(
            gmail=SimpleNamespace(enabled=True),
            gcal=SimpleNamespace(enabled=False),
        ),
    )

    class FakeGmail:
        def list_messages(self, *, max_results: int, query: str):
            return [{"id": "msg_2"}]

        def get_message(self, message_id: str) -> GmailMessage:
            return GmailMessage(
                id="msg_2",
                thread_id="thr_1",
                subject="Customer follow-up",
                sender="Alice <alice@example.com>",
                recipient="me@example.com",
                date="2026-04-09T07:30:00Z",
                snippet="Need your response before the customer call.",
                body_text="Need your response before the customer call.",
                labels=["INBOX", "UNREAD"],
            )

        def get_thread(self, thread_id: str):
            return [
                self.get_message("msg_2"),
                GmailMessage(
                    id="msg_3",
                    thread_id="thr_1",
                    subject="Re: Customer follow-up",
                    sender="me@example.com",
                    recipient="alice@example.com",
                    date="2026-04-09T08:00:00Z",
                    snippet="I'll share the updated timeline by Friday.",
                    body_text="I'll share the updated timeline by Friday.",
                    labels=["SENT"],
                ),
            ]

    with (
        patch("brain.cli.inbox_cmd.get_settings", return_value=patched_settings),
        patch("brain.connectors.gmail.GmailConnector.from_settings", return_value=FakeGmail()),
    ):
        result = runner.invoke(app, ["inbox", "promote-commitments", "--json"])

    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["created_count"] == 1
    created = payload["promotions"][0]
    assert created["status"] == "created"
    store = ProjectStore(settings.paths.db_path)
    record = store.get_commitment(created["commitment_id"])
    assert record is not None
    assert record.origin_type == "conversation"
    assert record.origin_ref == "email_thread_thr_1"
    assert record.owner_person_id
    assert record.metadata["conversation_id"] == "email_thread_thr_1"
    assert record.metadata["due_hint"] == "by Friday"


def test_inbox_promote_commitments_dedupes_existing_conversation_commitment(test_env) -> None:
    from brain.config import get_settings
    from brain.state import run_migrations
    from brain.projects.store import ProjectStore

    settings = get_settings()
    settings.shell_exec.cwd_root = test_env["temp_dir"]
    run_migrations(settings.paths.db_path)
    store = ProjectStore(settings.paths.db_path)
    existing = store.create_commitment(
        "I'll share the updated timeline by Friday",
        owner="Alice",
        owner_person_id="person_alice",
        origin_type="conversation",
        origin_ref="email_thread_thr_1",
        metadata={"conversation_id": "email_thread_thr_1"},
    )

    patched_settings = SimpleNamespace(
        paths=settings.paths,
        drafts=settings.drafts,
        shell_exec=settings.shell_exec,
        connectors=SimpleNamespace(
            gmail=SimpleNamespace(enabled=True),
            gcal=SimpleNamespace(enabled=False),
        ),
    )

    class FakeGmail:
        def list_messages(self, *, max_results: int, query: str):
            return [{"id": "msg_2"}]

        def get_message(self, message_id: str) -> GmailMessage:
            return GmailMessage(
                id="msg_2",
                thread_id="thr_1",
                subject="Customer follow-up",
                sender="Alice <alice@example.com>",
                recipient="me@example.com",
                date="2026-04-09T07:30:00Z",
                snippet="Need your response before the customer call.",
                body_text="Need your response before the customer call.",
                labels=["INBOX", "UNREAD"],
            )

        def get_thread(self, thread_id: str):
            return [
                self.get_message("msg_2"),
                GmailMessage(
                    id="msg_3",
                    thread_id="thr_1",
                    subject="Re: Customer follow-up",
                    sender="me@example.com",
                    recipient="alice@example.com",
                    date="2026-04-09T08:00:00Z",
                    snippet="I'll share the updated timeline by Friday.",
                    body_text="I'll share the updated timeline by Friday.",
                    labels=["SENT"],
                ),
            ]

    with (
        patch("brain.cli.inbox_cmd.get_settings", return_value=patched_settings),
        patch("brain.connectors.gmail.GmailConnector.from_settings", return_value=FakeGmail()),
    ):
        result = runner.invoke(app, ["inbox", "promote-commitments", "--json"])

    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["created_count"] == 0
    assert payload["existing_count"] == 1
    assert payload["promotions"][0]["commitment_id"] == existing.commitment_id


def test_inbox_promote_commitments_can_queue_reminders_for_due_email_promises(test_env) -> None:
    from brain.actions import GovernedActionStore
    from brain.config import get_settings
    from brain.state import run_migrations
    from brain.projects.store import ProjectStore

    settings = get_settings()
    settings.shell_exec.cwd_root = test_env["temp_dir"]
    run_migrations(settings.paths.db_path)

    patched_settings = SimpleNamespace(
        paths=settings.paths,
        drafts=settings.drafts,
        shell_exec=settings.shell_exec,
        proactivity=settings.proactivity,
        connectors=SimpleNamespace(
            gmail=SimpleNamespace(enabled=True),
            gcal=SimpleNamespace(enabled=False),
        ),
    )

    class FakeGmail:
        def list_messages(self, *, max_results: int, query: str):
            return [{"id": "msg_2"}]

        def get_message(self, message_id: str) -> GmailMessage:
            return GmailMessage(
                id="msg_2",
                thread_id="thr_1",
                subject="Customer follow-up",
                sender="Alice <alice@example.com>",
                recipient="me@example.com",
                date="2026-04-19T07:30:00Z",
                snippet="Need your response before the customer call.",
                body_text="Need your response before the customer call.",
                labels=["INBOX", "UNREAD"],
            )

        def get_thread(self, thread_id: str):
            return [
                self.get_message("msg_2"),
                GmailMessage(
                    id="msg_3",
                    thread_id="thr_1",
                    subject="Re: Customer follow-up",
                    sender="me@example.com",
                    recipient="alice@example.com",
                    date="2026-04-19T08:00:00Z",
                    snippet="I'll share the updated timeline by 2026-04-19.",
                    body_text="I'll share the updated timeline by 2026-04-19.",
                    labels=["SENT"],
                ),
            ]

    with (
        patch("brain.cli.inbox_cmd.get_settings", return_value=patched_settings),
        patch("brain.connectors.gmail.GmailConnector.from_settings", return_value=FakeGmail()),
    ):
        result = runner.invoke(
            app,
            ["inbox", "promote-commitments", "--queue-reminders", "--json"],
        )

    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["created_count"] == 1
    assert payload["queued_reminder_count"] == 1
    promotion = payload["promotions"][0]
    assert promotion["reminder_status"] == "queued"
    assert promotion["reminder_action_id"].startswith("act_")

    store = ProjectStore(settings.paths.db_path)
    record = store.get_commitment(promotion["commitment_id"])
    assert record is not None
    assert record.due_date == "2026-04-19"
    assert record.metadata["reminder_state"] == "pending"

    actions = GovernedActionStore(settings.paths.db_path).list_actions(limit=20)
    reminder = next(row for row in actions if row["action_id"] == promotion["reminder_action_id"])
    assert reminder["action_type"] == "commitment_reminder"
    assert reminder["source_ref"] == promotion["commitment_id"]
