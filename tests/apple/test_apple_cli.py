from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from typer.testing import CliRunner

from brain.apple.models import (
    AppleMailSearchResult,
    LocalAttendee,
    LocalCalendarEvent,
    LocalMailMessage,
    LocalPerson,
    LocalReminder,
    MeetingMailBundle,
)
from brain.cli import app
from brain.config import Settings

pytestmark = [pytest.mark.integration]


runner = CliRunner()


class _FakeAppleService:
    def health(self):
        class _Health:
            def model_dump(self, mode: str = "json"):
                return {"provider": "native", "state": "ok", "issues": []}

        return _Health()

    def search_mail(self, query: str, **kwargs):
        return AppleMailSearchResult(
            provider="native",
            query=query,
            messages=[
                LocalMailMessage(
                    message_id="msg_1",
                    stable_ref="Work Exchange/Inbox/msg_1",
                    account_name="Work Exchange",
                    mailbox="Inbox",
                    subject="Prep note",
                    sender=LocalPerson(email="pm@example.com"),
                    received_at=datetime(2026, 3, 8, tzinfo=UTC),
                    unread=True,
                    flagged=bool(kwargs.get("flagged_only")),
                    body_preview="Review prep body",
                    source_mode="native",
                )
            ],
        )

    def search_local_mail_index(self, query: str, **kwargs):
        return self.search_mail(query, **kwargs)

    def list_mailboxes(self, account: str | None = None):
        class _Mailbox:
            def __init__(self, account_name: str, name: str) -> None:
                self.account_name = account_name
                self.name = name

            def model_dump(self, mode: str = "json"):
                return {"account_name": self.account_name, "name": self.name}

        return [_Mailbox(account or "Work Exchange", "Inbox")]

    def get_message(self, identifier: str):
        return LocalMailMessage(
            message_id=identifier,
            stable_ref=f"Work Exchange/Inbox/{identifier}",
            account_name="Work Exchange",
            mailbox="Inbox",
            subject="Prep note",
            sender=LocalPerson(email="pm@example.com"),
            to=[LocalPerson(email="me@example.com")],
            received_at=datetime(2026, 3, 8, tzinfo=UTC),
            unread=True,
            body_preview="Short body preview",
            source_mode="native",
        )

    def get_indexed_message(self, identifier: str):
        return self.get_message(identifier)

    def get_next_meeting(self):
        return LocalCalendarEvent(
            event_id="evt_1",
            stable_ref="Work/evt_1",
            calendar_name="Work",
            title="Architecture sync",
            start_at=datetime(2026, 3, 8, 10, 0, tzinfo=UTC),
            location="Room 1",
            attendees=[LocalAttendee(person=LocalPerson(email="pm@example.com"))],
            source_mode="native",
        )

    def list_upcoming_events(self, **kwargs):
        class _Result:
            def model_dump(self, mode: str = "json"):
                return {
                    "provider": "native",
                    "events": [
                        {
                            "event_id": "evt_1",
                            "title": "Architecture sync",
                            "start_at": datetime(2026, 3, 8, 10, 0, tzinfo=UTC).isoformat(),
                            "calendar_name": "Work",
                        }
                    ],
                }

        return _Result()

    def get_event(self, identifier: str):
        return LocalCalendarEvent(
            event_id=identifier,
            stable_ref=f"Work/{identifier}",
            calendar_name="Work",
            title="Architecture sync",
            start_at=datetime(2026, 3, 8, 10, 0, tzinfo=UTC),
            location="Room 1",
            attendees=[LocalAttendee(person=LocalPerson(email="pm@example.com"))],
            source_mode="native",
        )

    def get_event_attendees(self, identifier: str):
        return ["pm@example.com", "eng@example.com"]

    def get_next_meeting_and_related_unread_emails(self):
        event = LocalCalendarEvent(
            event_id="evt_1",
            stable_ref="Work/evt_1",
            calendar_name="Work",
            title="Architecture sync",
            start_at=datetime(2026, 3, 8, 10, 0, tzinfo=UTC),
            attendees=[LocalAttendee(person=LocalPerson(email="pm@example.com"))],
            source_mode="native",
        )
        return MeetingMailBundle(
            provider="native",
            summary="Next meeting found.",
            unread_messages=[],
            attendee_emails=["pm@example.com"],
            event=event,
        )

    def list_open_reminders(
        self,
        *,
        list_names: list[str] | None = None,
        due_before: datetime | None = None,
        limit: int = 20,
    ):
        return [
            LocalReminder(
                reminder_id="rem_1",
                stable_ref="Personal/rem_1",
                list_name=(list_names or ["Personal"])[0],
                title="Ship reminder CLI",
                notes="Expose reminders via shared surfaces",
                due_at=due_before or datetime(2026, 3, 9, tzinfo=UTC),
                completed=False,
                source_mode="native",
            )
        ][:limit]

    def list_recently_completed_reminders(
        self,
        *,
        list_names: list[str] | None = None,
        completed_since: datetime | None = None,
        limit: int = 20,
    ):
        _ = completed_since
        return [
            LocalReminder(
                reminder_id="rem_done",
                stable_ref="Personal/rem_done",
                list_name=(list_names or ["Personal"])[0],
                title="Finished reminder",
                completed=True,
                completed_at=datetime(2026, 3, 8, 12, 0, tzinfo=UTC),
                source_mode="native",
            )
        ][:limit]

    def get_reminder(self, identifier: str):
        return LocalReminder(
            reminder_id=identifier,
            stable_ref=f"Personal/{identifier}",
            list_name="Personal",
            title="Ship reminder CLI",
            notes="Expose reminders via shared surfaces",
            due_at=datetime(2026, 3, 9, tzinfo=UTC),
            completed=False,
            source_mode="native",
        )

    def summarize_upcoming_day_with_actionable_mail(self):
        class _Summary:
            def model_dump(self, mode: str = "json"):
                return {
                    "provider": "native",
                    "summary": "1 upcoming event(s) in the next day; 1 unread message(s) from attendees.",  # noqa: E501
                    "events": [
                        {
                            "title": "Architecture sync",
                            "start_at": datetime(2026, 3, 8, 10, 0, tzinfo=UTC).isoformat(),
                        }
                    ],
                    "unread_messages": [],
                }

        return _Summary()

    def find_recent_mail_from_calendar_attendees(self, days: int = 14):
        class _Message:
            def model_dump(self, mode: str = "json"):
                return {
                    "subject": "Prep note",
                    "sender": {"email": "pm@example.com"},
                    "received_at": datetime(2026, 3, 8, tzinfo=UTC).isoformat(),
                }

        return [_Message()]

    def find_flagged_mail(
        self,
        *,
        days: int = 14,
        account: str | None = None,
        mailbox: str | None = None,
        limit: int = 20,
    ):
        return AppleMailSearchResult(
            provider="native",
            query="",
            messages=[
                LocalMailMessage(
                    message_id="msg_flagged",
                    stable_ref="Work Exchange/Inbox/msg_flagged",
                    account_name=account or "Work Exchange",
                    mailbox=mailbox or "Inbox",
                    subject="Flagged prep",
                    sender=LocalPerson(email="pm@example.com"),
                    received_at=datetime(2026, 3, 8, tzinfo=UTC),
                    flagged=True,
                    body_preview="Flagged prep body",
                    source_mode="native",
                )
            ],
            limit=limit,
        )

    def find_flagged_mail_local_index(
        self,
        *,
        days: int = 14,
        account: str | None = None,
        mailbox: str | None = None,
        limit: int = 20,
    ):
        return self.find_flagged_mail(
            days=days,
            account=account,
            mailbox=mailbox,
            limit=limit,
        )

    def index_status(self):
        return {
            "enabled": True,
            "total_messages": 12,
            "last_indexed_at": "2026-03-08T00:00:00+00:00",
        }

    def rebuild_local_mail_index(self, **kwargs):
        return {
            "provider": "native",
            "enabled": True,
            "days": kwargs.get("days"),
            "mailbox_count": 1,
            "scanned_messages": 20,
            "upserted_messages": 20,
            "limit_per_mailbox": kwargs.get("limit_per_mailbox"),
            "timeout_seconds": kwargs.get("timeout_seconds"),
        }


def test_apple_health_command(monkeypatch, test_env) -> None:
    _ = test_env
    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    result = runner.invoke(app, ["apple", "health", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["provider"] == "native"


def test_apple_cli_prefers_native_provider_from_factory(monkeypatch, test_env) -> None:
    _ = test_env
    requested: dict[str, object] = {}

    def _fake_factory(*, preferred_provider: str | None = None):
        requested["preferred_provider"] = preferred_provider
        return _FakeAppleService()

    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", _fake_factory)
    result = runner.invoke(app, ["apple", "reminders", "list", "--json"])
    assert result.exit_code == 0
    assert requested["preferred_provider"] == "native"


def test_apple_mail_search_command(monkeypatch, test_env) -> None:
    _ = test_env
    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    result = runner.invoke(app, ["apple", "mail", "search", "prep", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["query"] == "prep"
    assert payload["messages"][0]["subject"] == "Prep note"


def test_apple_mail_search_command_uses_local_index_by_default(monkeypatch, test_env) -> None:
    _ = test_env

    class _TrackingAppleService(_FakeAppleService):
        def __init__(self) -> None:
            self.calls: list[str] = []

        def search_local_mail_index(self, query: str, **kwargs):
            self.calls.append("search_local_mail_index")
            return super().search_local_mail_index(query, **kwargs)

        def search_mail(self, query: str, **kwargs):
            self.calls.append("search_mail")
            return super().search_mail(query, **kwargs)

    service = _TrackingAppleService()
    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: service)
    result = runner.invoke(app, ["apple", "mail", "search", "prep", "--json"])
    assert result.exit_code == 0
    assert service.calls[0] == "search_local_mail_index"
    assert "search_mail" in service.calls


def test_apple_mail_search_command_live_uses_provider(monkeypatch, test_env) -> None:
    _ = test_env

    class _TrackingAppleService(_FakeAppleService):
        def __init__(self) -> None:
            self.calls: list[str] = []

        def search_local_mail_index(self, query: str, **kwargs):
            self.calls.append("search_local_mail_index")
            return super().search_local_mail_index(query, **kwargs)

        def search_mail(self, query: str, **kwargs):
            self.calls.append("search_mail")
            return super().search_mail(query, **kwargs)

    service = _TrackingAppleService()
    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: service)
    result = runner.invoke(app, ["apple", "mail", "search", "prep", "--live", "--json"])
    assert result.exit_code == 0
    assert service.calls == ["search_mail"]


def test_apple_mail_search_command_requires_local_index(monkeypatch, test_env) -> None:
    _ = test_env

    class _EmptyIndexAppleService(_FakeAppleService):
        def index_status(self):
            return {"enabled": False, "total_messages": 0, "last_indexed_at": None}

    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _EmptyIndexAppleService())
    result = runner.invoke(app, ["apple", "mail", "search", "prep", "--json"])
    assert result.exit_code == 1
    assert "apple index rebuild --days 30" in result.stdout


def test_apple_mail_search_command_flagged(monkeypatch, test_env) -> None:
    _ = test_env
    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    result = runner.invoke(app, ["apple", "mail", "search", "prep", "--flagged-only", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["messages"][0]["flagged"] is True


def test_apple_mailboxes_command(monkeypatch, test_env) -> None:
    _ = test_env
    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    result = runner.invoke(app, ["apple", "mail", "mailboxes", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload[0]["name"] == "Inbox"


def test_apple_mail_get_command(monkeypatch, test_env) -> None:
    _ = test_env
    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    result = runner.invoke(app, ["apple", "mail", "get", "msg_1", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["message_id"] == "msg_1"


def test_apple_mail_get_command_renders_local_time(monkeypatch, test_env) -> None:
    _ = test_env
    settings = Settings()
    settings.time.timezone = "Asia/Kolkata"
    monkeypatch.setattr("brain.cli.apple_cmd.get_settings", lambda: settings)
    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    result = runner.invoke(app, ["apple", "mail", "get", "msg_1"])
    assert result.exit_code == 0
    assert "2026-03-08 05:30 AM IST" in result.stdout


def test_apple_mail_get_command_uses_local_index_by_default(monkeypatch, test_env) -> None:
    _ = test_env

    class _TrackingAppleService(_FakeAppleService):
        def __init__(self) -> None:
            self.calls: list[str] = []

        def get_indexed_message(self, identifier: str):
            self.calls.append("get_indexed_message")
            return super().get_indexed_message(identifier)

        def get_message(self, identifier: str):
            self.calls.append("get_message")
            return super().get_message(identifier)

    service = _TrackingAppleService()
    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: service)
    result = runner.invoke(app, ["apple", "mail", "get", "msg_1", "--json"])
    assert result.exit_code == 0
    assert service.calls[0] == "get_indexed_message"
    assert "get_message" in service.calls


def test_apple_mail_ingest_command(monkeypatch, test_env) -> None:
    _ = test_env
    captured: dict[str, object] = {}

    def _fake_ingest(capture, *, defer: bool):
        captured["source_type"] = capture.source_type.value
        captured["source_ref"] = capture.source_ref
        captured["defer"] = defer
        return {
            "capture_id": "cap_1",
            "status": "indexed",
            "source_type": capture.source_type.value,
        }

    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    monkeypatch.setattr("brain.cli.apple_cmd._ingest_capture", _fake_ingest)
    result = runner.invoke(app, ["apple", "mail", "ingest", "msg_1", "--defer", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["capture_id"] == "cap_1"
    assert captured["source_type"] == "apple_mail"
    assert captured["defer"] is True


def test_apple_mail_ingest_search_command(monkeypatch, test_env) -> None:
    _ = test_env
    source_types: list[str] = []

    def _fake_ingest(capture, *, defer: bool):
        source_types.append(capture.source_type.value)
        return {"capture_id": f"cap_{len(source_types)}", "status": "indexed"}

    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    monkeypatch.setattr("brain.cli.apple_cmd._ingest_capture", _fake_ingest)
    result = runner.invoke(app, ["apple", "mail", "ingest-search", "prep", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload[0]["capture_id"] == "cap_1"
    assert source_types == ["apple_mail"]


def test_apple_mail_ingest_flagged_command(monkeypatch, test_env) -> None:
    _ = test_env
    source_types: list[str] = []

    def _fake_ingest(capture, *, defer: bool):
        source_types.append(capture.source_type.value)
        return {"capture_id": "cap_flagged", "status": "indexed"}

    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    monkeypatch.setattr("brain.cli.apple_cmd._ingest_capture", _fake_ingest)
    result = runner.invoke(app, ["apple", "mail", "ingest-flagged", "--days", "7", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload[0]["capture_id"] == "cap_flagged"
    assert source_types == ["apple_mail"]


def test_apple_workflow_next_meeting_command(monkeypatch, test_env) -> None:
    _ = test_env
    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    result = runner.invoke(app, ["apple", "workflow", "next-meeting-unread-mail", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["provider"] == "native"
    assert payload["event"]["title"] == "Architecture sync"


def test_apple_calendar_upcoming_command(monkeypatch, test_env) -> None:
    _ = test_env
    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    result = runner.invoke(app, ["apple", "calendar", "upcoming", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["events"][0]["event_id"] == "evt_1"


def test_apple_calendar_get_command(monkeypatch, test_env) -> None:
    _ = test_env
    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    result = runner.invoke(app, ["apple", "calendar", "get", "evt_1", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["event_id"] == "evt_1"


def test_apple_calendar_get_command_renders_local_time(monkeypatch, test_env) -> None:
    _ = test_env
    settings = Settings()
    settings.time.timezone = "Asia/Kolkata"
    monkeypatch.setattr("brain.cli.apple_cmd.get_settings", lambda: settings)
    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    result = runner.invoke(app, ["apple", "calendar", "get", "evt_1"])
    assert result.exit_code == 0
    assert "2026-03-08 03:30 PM IST" in result.stdout


def test_apple_calendar_attendees_command(monkeypatch, test_env) -> None:
    _ = test_env
    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    result = runner.invoke(app, ["apple", "calendar", "attendees", "evt_1", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload == ["pm@example.com", "eng@example.com"]


def test_apple_calendar_ingest_next_command(monkeypatch, test_env) -> None:
    _ = test_env
    captured: dict[str, object] = {}

    def _fake_ingest(capture, *, defer: bool):
        captured["source_type"] = capture.source_type.value
        return {
            "capture_id": "cap_evt",
            "status": "indexed",
            "source_type": capture.source_type.value,
        }

    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    monkeypatch.setattr("brain.cli.apple_cmd._ingest_capture", _fake_ingest)
    result = runner.invoke(app, ["apple", "calendar", "ingest-next", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["capture_id"] == "cap_evt"
    assert captured["source_type"] == "apple_calendar_event"


def test_apple_reminders_list_command(monkeypatch, test_env) -> None:
    _ = test_env
    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    result = runner.invoke(app, ["apple", "reminders", "list", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload[0]["reminder_id"] == "rem_1"
    assert payload[0]["title"] == "Ship reminder CLI"


def test_apple_reminders_completed_command(monkeypatch, test_env) -> None:
    _ = test_env
    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    result = runner.invoke(app, ["apple", "reminders", "completed", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload[0]["completed"] is True


def test_apple_reminders_get_command(monkeypatch, test_env) -> None:
    _ = test_env
    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    result = runner.invoke(app, ["apple", "reminders", "get", "rem_1", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["reminder_id"] == "rem_1"


def test_apple_reminders_get_command_renders_local_time(monkeypatch, test_env) -> None:
    _ = test_env
    settings = Settings()
    settings.time.timezone = "Asia/Kolkata"
    monkeypatch.setattr("brain.cli.apple_cmd.get_settings", lambda: settings)
    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    result = runner.invoke(app, ["apple", "reminders", "get", "rem_1"])
    assert result.exit_code == 0
    assert "2026-03-09 05:30 AM IST" in result.stdout


def test_apple_reminders_ingest_command(monkeypatch, test_env) -> None:
    _ = test_env
    captured: dict[str, object] = {}

    def _fake_ingest(capture, *, defer: bool):
        captured["source_type"] = capture.source_type.value
        captured["source_ref"] = capture.source_ref
        captured["defer"] = defer
        return {
            "capture_id": "cap_rem",
            "status": "indexed",
            "source_type": capture.source_type.value,
        }

    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    monkeypatch.setattr("brain.cli.apple_cmd._ingest_capture", _fake_ingest)
    result = runner.invoke(app, ["apple", "reminders", "ingest", "rem_1", "--defer", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["capture_id"] == "cap_rem"
    assert captured["source_type"] == "apple_reminder"
    assert captured["source_ref"] == "Personal/rem_1"
    assert captured["defer"] is True


def test_apple_workflow_day_summary_command(monkeypatch, test_env) -> None:
    _ = test_env
    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    result = runner.invoke(app, ["apple", "workflow", "day-summary", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["events"][0]["title"] == "Architecture sync"


def test_apple_workflow_recent_attendee_mail_command(monkeypatch, test_env) -> None:
    _ = test_env
    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    result = runner.invoke(
        app, ["apple", "workflow", "recent-attendee-mail", "--days", "7", "--json"]
    )
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload[0]["subject"] == "Prep note"


def test_apple_workflow_ingest_next_meeting_context_command(monkeypatch, test_env) -> None:
    _ = test_env
    captured: dict[str, object] = {}

    def _fake_ingest(capture, *, defer: bool):
        captured["source_type"] = capture.source_type.value
        return {
            "capture_id": "cap_ctx",
            "status": "indexed",
            "source_type": capture.source_type.value,
        }

    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    monkeypatch.setattr("brain.cli.apple_cmd._ingest_capture", _fake_ingest)
    result = runner.invoke(app, ["apple", "workflow", "ingest-next-meeting-context", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["capture_id"] == "cap_ctx"
    assert captured["source_type"] == "apple_meeting_context"


def test_apple_index_status_command(monkeypatch, test_env) -> None:
    _ = test_env
    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    result = runner.invoke(app, ["apple", "index", "status", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["enabled"] is True
    assert payload["total_messages"] == 12


def test_apple_index_rebuild_command(monkeypatch, test_env) -> None:
    _ = test_env
    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    result = runner.invoke(app, ["apple", "index", "rebuild", "--days", "14", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["days"] == 14
    assert payload["upserted_messages"] == 20


def test_apple_index_rebuild_command_forwards_timeout(monkeypatch, test_env) -> None:
    _ = test_env
    monkeypatch.setattr("brain.cli.apple_cmd.get_apple_service", lambda: _FakeAppleService())
    result = runner.invoke(
        app,
        ["apple", "index", "rebuild", "--days", "14", "--timeout-seconds", "90", "--json"],
    )
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["timeout_seconds"] == 90
