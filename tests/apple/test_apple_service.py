from __future__ import annotations

from datetime import UTC, datetime, timedelta

from brain.apple.models import (
    LocalAttendee,
    LocalCalendarEvent,
    LocalMailMessage,
    LocalPerson,
    LocalReminder,
    ProviderHealth,
)
from brain.apple.providers.base import AppleDataProvider, AppleProviderError
from brain.apple.service import AppleIntegrationService
from brain.config import get_settings


class _FakeProvider(AppleDataProvider):
    def __init__(self, *, name: str, health_state: str = "ok") -> None:
        self.provider_name = name
        self._health_state = health_state
        self.messages: list[LocalMailMessage] = []
        self.events: list[LocalCalendarEvent] = []
        self.reminders: list[LocalReminder] = []

    def health(self) -> ProviderHealth:
        return ProviderHealth(provider=self.provider_name, state=self._health_state)

    def list_mailboxes(self, *, account: str | None = None):
        return []

    def search_mail(
        self,
        query: str,
        *,
        account: str | None = None,
        mailbox: str | None = None,
        unread_only: bool | None = None,
        flagged_only: bool | None = None,
        sender: str | None = None,
        subject: str | None = None,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
        limit: int = 20,
    ):
        rows = self.messages
        if sender:
            rows = [item for item in rows if item.sender.email == sender]
        if unread_only:
            rows = [item for item in rows if item.unread]
        if flagged_only:
            rows = [item for item in rows if item.flagged]
        if date_from:
            rows = [item for item in rows if item.received_at and item.received_at >= date_from]
        return rows[:limit]

    def get_message(self, identifier: str):
        for item in self.messages:
            if identifier in {item.message_id, item.stable_ref}:
                return item
        return None

    def list_upcoming_events(
        self,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        calendar_names: list[str] | None = None,
        limit: int = 20,
    ):
        rows = self.events
        if start:
            rows = [item for item in rows if item.start_at >= start]
        if end:
            rows = [item for item in rows if item.start_at <= end]
        return rows[:limit]

    def get_next_meeting(self, *, now: datetime | None = None):
        rows = sorted(self.events, key=lambda item: item.start_at)
        floor = now or datetime.now(UTC)
        for item in rows:
            if item.start_at >= floor:
                return item
        return None

    def get_event(self, identifier: str):
        for item in self.events:
            if identifier in {item.event_id, item.stable_ref}:
                return item
        return None

    def get_event_attendees(self, identifier: str):
        event = self.get_event(identifier)
        if event is None:
            return []
        return [att.person.email or "" for att in event.attendees if att.person.email]

    def list_reminders(
        self,
        *,
        list_names: list[str] | None = None,
        include_completed: bool = False,
        due_before: datetime | None = None,
        limit: int = 20,
    ):
        rows = self.reminders
        if list_names:
            rows = [item for item in rows if item.list_name in list_names]
        if include_completed:
            rows = [item for item in rows if item.completed]
        else:
            rows = [item for item in rows if not item.completed]
        if due_before:
            rows = [item for item in rows if item.due_at is None or item.due_at <= due_before]
        return rows[:limit]

    def get_reminder(self, identifier: str):
        for item in self.reminders:
            if identifier in {item.reminder_id, item.stable_ref}:
                return item
        return None


class _FailingSearchProvider(_FakeProvider):
    def search_mail(
        self,
        query: str,
        *,
        account: str | None = None,
        mailbox: str | None = None,
        unread_only: bool | None = None,
        flagged_only: bool | None = None,
        sender: str | None = None,
        subject: str | None = None,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
        limit: int = 20,
    ):
        raise AppleProviderError("search_mail:MCP_CALL_FAILED")


class _ExplodingHealthProvider(_FakeProvider):
    def health(self) -> ProviderHealth:
        raise RuntimeError("health should not be called")


def test_service_prefers_native_when_healthy(test_env) -> None:
    settings = get_settings()
    settings.apple.enabled = True
    settings.apple.preferred_provider = "auto"
    native = _FakeProvider(name="native")
    mcp = _FakeProvider(name="mcp", health_state="unavailable")
    service = AppleIntegrationService(settings=settings, native_provider=native, mcp_provider=mcp)
    assert service.health().provider == "native"


def test_service_falls_back_to_mcp_when_native_unavailable(test_env) -> None:
    settings = get_settings()
    settings.apple.enabled = True
    settings.apple.preferred_provider = "auto"
    native = _FakeProvider(name="native", health_state="unavailable")
    mcp = _FakeProvider(name="mcp")
    service = AppleIntegrationService(settings=settings, native_provider=native, mcp_provider=mcp)
    assert service.health().provider == "mcp"


def test_service_search_mail_falls_back_from_mcp_runtime_failure_to_native(test_env) -> None:
    settings = get_settings()
    settings.apple.enabled = True
    settings.apple.preferred_provider = "mcp"
    native = _FakeProvider(name="native")
    native.messages = [
        LocalMailMessage(
            message_id="msg_1",
            stable_ref="mail/msg_1",
            subject="Review prep",
            sender=LocalPerson(email="pm@example.com"),
            received_at=datetime.now(UTC),
            unread=True,
            source_mode="native",
        )
    ]
    mcp = _FailingSearchProvider(name="mcp")
    service = AppleIntegrationService(settings=settings, native_provider=native, mcp_provider=mcp)
    result = service.search_mail("review prep", unread_only=True, limit=10)
    assert result.provider == "native"
    assert [item.message_id for item in result.messages] == ["msg_1"]


def test_service_does_not_probe_mcp_health_when_native_is_primary_and_healthy(test_env) -> None:
    settings = get_settings()
    settings.apple.enabled = True
    settings.apple.preferred_provider = "auto"
    native = _FakeProvider(name="native")
    mcp = _ExplodingHealthProvider(name="mcp")
    service = AppleIntegrationService(settings=settings, native_provider=native, mcp_provider=mcp)
    assert service.health().provider == "native"


def test_next_meeting_and_related_unread_mail_correlates_attendees(test_env) -> None:
    settings = get_settings()
    settings.apple.enabled = True
    settings.apple.unread_lookback_days = 14
    native = _FakeProvider(name="native")
    event = LocalCalendarEvent(
        event_id="evt_1",
        stable_ref="cal/evt_1",
        title="Product review",
        start_at=datetime.now(UTC) + timedelta(hours=1),
        attendees=[
            LocalAttendee(person=LocalPerson(email="pm@example.com")),
            LocalAttendee(person=LocalPerson(email="eng@example.com")),
        ],
        source_mode="native",
    )
    native.events = [event]
    native.messages = [
        LocalMailMessage(
            message_id="msg_1",
            stable_ref="mail/msg_1",
            subject="Review prep",
            sender=LocalPerson(email="pm@example.com"),
            received_at=datetime.now(UTC) - timedelta(days=1),
            unread=True,
            source_mode="native",
        ),
        LocalMailMessage(
            message_id="msg_2",
            stable_ref="mail/msg_2",
            subject="Old note",
            sender=LocalPerson(email="other@example.com"),
            received_at=datetime.now(UTC) - timedelta(days=1),
            unread=True,
            source_mode="native",
        ),
    ]
    service = AppleIntegrationService(settings=settings, native_provider=native)
    bundle = service.get_next_meeting_and_related_unread_emails()
    assert bundle.event is not None
    assert bundle.event.title == "Product review"
    assert len(bundle.unread_messages) == 1
    assert bundle.unread_messages[0].sender.email == "pm@example.com"


def test_day_summary_suppresses_all_day_birthdays_from_actionable_events(test_env) -> None:
    settings = get_settings()
    settings.apple.enabled = True
    settings.apple.unread_lookback_days = 14
    native = _FakeProvider(name="native")
    now = datetime.now(UTC)
    native.events = [
        LocalCalendarEvent(
            event_id="evt_bday",
            stable_ref="cal/evt_bday",
            title="Vineet Jawa's Birthday",
            start_at=now + timedelta(hours=1),
            end_at=now + timedelta(hours=2),
            all_day=True,
            source_mode="native",
        ),
        LocalCalendarEvent(
            event_id="evt_sync",
            stable_ref="cal/evt_sync",
            title="Product review",
            start_at=now + timedelta(hours=3),
            attendees=[LocalAttendee(person=LocalPerson(email="pm@example.com"))],
            source_mode="native",
        ),
    ]
    native.messages = [
        LocalMailMessage(
            message_id="msg_1",
            stable_ref="mail/msg_1",
            subject="Review prep",
            sender=LocalPerson(email="pm@example.com"),
            received_at=now - timedelta(days=1),
            unread=True,
            source_mode="native",
        )
    ]
    service = AppleIntegrationService(settings=settings, native_provider=native)

    summary = service.summarize_upcoming_day_with_actionable_mail()

    assert [event.title for event in summary.events] == ["Vineet Jawa's Birthday", "Product review"]
    assert [event.title for event in summary.actionable_events] == ["Product review"]
    assert [event.title for event in summary.low_salience_events] == ["Vineet Jawa's Birthday"]
    assert summary.low_salience_reasons == {"evt_bday": "birthday_all_day"}
    assert "1 actionable event(s)" in summary.summary
    assert "1 low-salience all-day event(s) suppressed" in summary.summary
    assert len(summary.unread_messages) == 1


def test_service_uses_fallback_when_disabled(test_env) -> None:
    settings = get_settings()
    settings.apple.enabled = False
    native = _FakeProvider(name="native")
    service = AppleIntegrationService(settings=settings, native_provider=native)
    health = service.health()
    assert health.provider == "fallback"
    assert health.state == "unavailable"


def test_service_uses_local_index_when_enabled(test_env) -> None:
    settings = get_settings()
    settings.apple.enabled = True
    settings.apple.local_index_enabled = True
    native = _FakeProvider(name="native")
    native.messages = [
        LocalMailMessage(
            message_id="msg_1",
            stable_ref="mail/msg_1",
            subject="Review prep",
            sender=LocalPerson(email="pm@example.com"),
            received_at=datetime.now(UTC),
            unread=True,
            body_preview="migration rollout plan",
            body_text="migration rollout plan",
            source_mode="native",
        )
    ]
    service = AppleIntegrationService(settings=settings, native_provider=native)
    first = service.search_mail("migration", limit=5)
    assert first.cache_hit is False
    second = service.search_mail("migration", limit=5)
    assert second.cache_hit is True
    assert len(second.messages) == 1


def test_service_uses_local_index_without_provider_probe_on_cache_hit(test_env) -> None:
    settings = get_settings()
    settings.apple.enabled = True
    settings.apple.local_index_enabled = True
    native = _ExplodingHealthProvider(name="native")
    service = AppleIntegrationService(settings=settings, native_provider=native)
    service._index_store.upsert_messages(  # type: ignore[attr-defined]
        [
            LocalMailMessage(
                message_id="msg_cached",
                stable_ref="mail/msg_cached",
                subject="Migration prep",
                sender=LocalPerson(email="pm@example.com"),
                received_at=datetime.now(UTC),
                unread=True,
                body_preview="migration rollout plan",
                body_text="migration rollout plan",
                source_mode="native",
            )
        ]
    )
    result = service.search_mail("migration", limit=5)
    assert result.cache_hit is True
    assert [item.message_id for item in result.messages] == ["msg_cached"]


def test_service_get_reminder_returns_matching_item(test_env) -> None:
    settings = get_settings()
    settings.apple.enabled = True
    native = _FakeProvider(name="native")
    native.reminders = [
        LocalReminder(
            reminder_id="rem_1",
            stable_ref="Personal/rem_1",
            list_name="Personal",
            title="Ship reminder CLI",
            due_at=datetime.now(UTC) + timedelta(days=1),
            completed=False,
            source_mode="native",
        )
    ]
    service = AppleIntegrationService(settings=settings, native_provider=native)
    reminder = service.get_reminder("Personal/rem_1")
    assert reminder is not None
    assert reminder.title == "Ship reminder CLI"


def test_rebuild_local_mail_index_scans_mailboxes(test_env) -> None:
    settings = get_settings()
    settings.apple.enabled = True
    settings.apple.local_index_enabled = True
    native = _FakeProvider(name="native")
    native.messages = [
        LocalMailMessage(
            message_id="msg_1",
            stable_ref="Work Exchange/Inbox/msg_1",
            account_name="Work Exchange",
            mailbox="Inbox",
            subject="Prep note",
            sender=LocalPerson(email="pm@example.com"),
            received_at=datetime.now(UTC),
            unread=True,
            source_mode="native",
        )
    ]

    def _mailboxes(*, account: str | None = None):
        from brain.apple.models import LocalMailbox

        return [LocalMailbox(mailbox_id="mbx_1", account_name="Work Exchange", name="Inbox")]

    native.list_mailboxes = _mailboxes  # type: ignore[method-assign]
    service = AppleIntegrationService(settings=settings, native_provider=native)
    payload = service.rebuild_local_mail_index(days=7, limit_per_mailbox=50)
    assert payload["mailbox_count"] == 1
    assert payload["scanned_messages"] == 1
    assert payload["upserted_messages"] == 1


def test_rebuild_local_mail_index_works_when_config_flag_is_disabled(test_env) -> None:
    settings = get_settings()
    settings.apple.enabled = True
    settings.apple.local_index_enabled = False
    native = _FakeProvider(name="native")
    native.messages = [
        LocalMailMessage(
            message_id="msg_bootstrap",
            stable_ref="Work Exchange/Inbox/msg_bootstrap",
            account_name="Work Exchange",
            mailbox="Inbox",
            subject="Bootstrap index",
            sender=LocalPerson(email="pm@example.com"),
            received_at=datetime.now(UTC),
            unread=True,
            source_mode="native",
        )
    ]

    def _mailboxes(*, account: str | None = None):
        from brain.apple.models import LocalMailbox

        return [LocalMailbox(mailbox_id="mbx_1", account_name="Work Exchange", name="Inbox")]

    native.list_mailboxes = _mailboxes  # type: ignore[method-assign]
    service = AppleIntegrationService(settings=settings, native_provider=native)
    payload = service.rebuild_local_mail_index(days=7, limit_per_mailbox=50)
    assert payload["enabled"] is False
    assert payload["mailbox_count"] == 1
    assert payload["upserted_messages"] == 1


def test_provider_for_rebuild_uses_longer_native_timeout(test_env, monkeypatch) -> None:
    settings = get_settings()
    settings.apple.enabled = True
    settings.apple.index_rebuild_timeout_s = 75
    created: dict[str, int] = {}

    class _CapturedNativeProvider(_FakeProvider):
        def __init__(self, **kwargs) -> None:
            super().__init__(name="native")
            created["script_timeout_s"] = int(kwargs["script_timeout_s"])

    monkeypatch.setattr("brain.apple.service.NativeAppleDataProvider", _CapturedNativeProvider)
    service = AppleIntegrationService(settings=settings)
    provider = service._provider_for_rebuild()  # type: ignore[attr-defined]
    assert provider.provider_name == "native"
    assert created["script_timeout_s"] == 75


def test_find_flagged_mail_filters_recent_flagged_messages(test_env) -> None:
    settings = get_settings()
    settings.apple.enabled = True
    native = _FakeProvider(name="native")
    native.messages = [
        LocalMailMessage(
            message_id="msg_1",
            stable_ref="mail/msg_1",
            subject="Follow up",
            sender=LocalPerson(email="pm@example.com"),
            received_at=datetime.now(UTC) - timedelta(days=1),
            flagged=True,
            source_mode="native",
        ),
        LocalMailMessage(
            message_id="msg_2",
            stable_ref="mail/msg_2",
            subject="Old flagged",
            sender=LocalPerson(email="pm@example.com"),
            received_at=datetime.now(UTC) - timedelta(days=30),
            flagged=True,
            source_mode="native",
        ),
        LocalMailMessage(
            message_id="msg_3",
            stable_ref="mail/msg_3",
            subject="Unread only",
            sender=LocalPerson(email="pm@example.com"),
            received_at=datetime.now(UTC) - timedelta(days=1),
            flagged=False,
            source_mode="native",
        ),
    ]
    service = AppleIntegrationService(settings=settings, native_provider=native)
    result = service.find_flagged_mail(days=7, limit=10)
    assert [item.message_id for item in result.messages] == ["msg_1"]
