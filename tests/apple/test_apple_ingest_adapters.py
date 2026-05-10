from __future__ import annotations

from datetime import UTC, datetime

from brain.apple.models import (
    LocalAttendee,
    LocalCalendarEvent,
    LocalMailMessage,
    LocalPerson,
    MeetingMailBundle,
)
from brain.ingest.adapters import (
    capture_from_apple_calendar_event,
    capture_from_apple_mail,
    capture_from_next_meeting_context,
)
from brain.ingest.models import SourceType, UserIntent


def test_capture_from_apple_mail_wraps_message() -> None:
    message = LocalMailMessage(
        message_id="msg_1",
        stable_ref="Work Exchange/Inbox/msg_1",
        account_name="Work Exchange",
        mailbox="Inbox",
        subject="Prep note",
        sender=LocalPerson(display_name="PM", email="pm@example.com"),
        to=[LocalPerson(display_name="Me", email="me@example.com")],
        received_at=datetime(2026, 3, 9, 9, 0, tzinfo=UTC),
        unread=True,
        body_text="Agenda and prep items.",
        source_mode="native",
    )

    capture = capture_from_apple_mail(message, tags=["prep"], project="secondbrain")

    assert capture.source_type == SourceType.APPLE_MAIL
    assert capture.user_intent == UserIntent.REFERENCE
    assert capture.project_hint == "secondbrain"
    assert "apple-mail" in capture.tags
    assert capture.source_ref == message.stable_ref
    assert capture.metadata["apple"]["message_id"] == "msg_1"
    assert "Agenda and prep items." in (capture.raw_text or "")


def test_capture_from_apple_calendar_event_wraps_event() -> None:
    event = LocalCalendarEvent(
        event_id="evt_1",
        stable_ref="Work/evt_1",
        calendar_name="Work",
        title="Architecture sync",
        start_at=datetime(2026, 3, 9, 10, 0, tzinfo=UTC),
        end_at=datetime(2026, 3, 9, 10, 30, tzinfo=UTC),
        location="Room 1",
        attendees=[LocalAttendee(person=LocalPerson(email="pm@example.com"))],
        source_mode="native",
    )

    capture = capture_from_apple_calendar_event(event, tags=["calendar"])

    assert capture.source_type == SourceType.APPLE_CALENDAR_EVENT
    assert capture.user_intent == UserIntent.MEETING
    assert capture.title_hint == "Architecture sync"
    assert capture.metadata["apple"]["event_id"] == "evt_1"
    assert "Architecture sync" in (capture.raw_text or "")


def test_capture_from_next_meeting_context_wraps_bundle() -> None:
    event = LocalCalendarEvent(
        event_id="evt_1",
        stable_ref="Work/evt_1",
        calendar_name="Work",
        title="Architecture sync",
        start_at=datetime(2026, 3, 9, 10, 0, tzinfo=UTC),
        attendees=[LocalAttendee(person=LocalPerson(email="pm@example.com"))],
        source_mode="native",
    )
    message = LocalMailMessage(
        message_id="msg_1",
        stable_ref="Work Exchange/Inbox/msg_1",
        account_name="Work Exchange",
        mailbox="Inbox",
        subject="Prep note",
        sender=LocalPerson(email="pm@example.com"),
        received_at=datetime(2026, 3, 8, 8, 0, tzinfo=UTC),
        unread=True,
        body_preview="Bring the rollout plan.",
        source_mode="native",
    )
    bundle = MeetingMailBundle(
        provider="native",
        event=event,
        attendee_emails=["pm@example.com"],
        unread_messages=[message],
        summary="Next meeting found.",
    )

    capture = capture_from_next_meeting_context(bundle, project="secondbrain")

    assert capture.source_type == SourceType.APPLE_MEETING_CONTEXT
    assert capture.user_intent == UserIntent.MEETING
    assert capture.metadata["apple"]["message_ids"] == ["msg_1"]
    assert "Unread Attendee Mail" in (capture.raw_text or "")
