"""Adapters that convert local Apple Mail/Calendar data into RawCapture."""

from __future__ import annotations

from collections.abc import Iterable

from brain.apple import LocalCalendarEvent, LocalMailMessage, MeetingMailBundle
from brain.ingest.models import RawCapture, SourceType, UserIntent


def capture_from_apple_mail(
    message: LocalMailMessage,
    *,
    tags: list[str] | None = None,
    project: str | None = None,
) -> RawCapture:
    """Wrap one Apple Mail message in the universal Input OS envelope."""
    sender = _person_label(message.sender.display_name, message.sender.email)
    to_list = [_person_label(item.display_name, item.email) for item in message.to]
    cc_list = [_person_label(item.display_name, item.email) for item in message.cc]
    body = message.body_text or message.body_preview or ""
    raw_text = "\n".join(
        line
        for line in [
            f"# Email: {message.subject or '(no subject)'}",
            "",
            f"Source Ref: {message.stable_ref}",
            f"Account: {message.account_name or '-'}",
            f"Mailbox: {message.mailbox or '-'}",
            f"From: {sender}",
            f"To: {', '.join(to_list) if to_list else '-'}",
            f"Cc: {', '.join(cc_list) if cc_list else '-'}",
            f"Received At: {message.received_at.isoformat() if message.received_at else '-'}",
            f"Unread: {'yes' if message.unread else 'no'}",
            f"Flagged: {'yes' if message.flagged else 'no'}",
            "",
            "## Body",
            "",
            body.strip(),
        ]
        if line is not None
    ).strip()
    capture = RawCapture(
        source_type=SourceType.APPLE_MAIL,
        source_ref=message.stable_ref,
        title_hint=message.subject or "Email",
        raw_text=raw_text,
        tags=_merge_tags(tags, "email", "apple-mail"),
        project_hint=project,
        people_hint=_people_hints([sender, *to_list, *cc_list]),
        user_intent=UserIntent.REFERENCE,
        metadata={
            "apple": {
                "source_kind": "mail",
                "source_mode": message.source_mode,
                "message_id": message.message_id,
                "stable_ref": message.stable_ref,
                "account_name": message.account_name,
                "mailbox": message.mailbox,
                "sender_email": message.sender.email,
                "to_emails": [item.email for item in message.to if item.email],
                "cc_emails": [item.email for item in message.cc if item.email],
                "received_at": message.received_at.isoformat() if message.received_at else None,
                "sent_at": message.sent_at.isoformat() if message.sent_at else None,
                "unread": message.unread,
                "flagged": message.flagged,
                "attachment_names": [item.name for item in message.attachments],
            }
        },
    )
    capture.compute_checksum()
    return capture


def capture_from_apple_calendar_event(
    event: LocalCalendarEvent,
    *,
    tags: list[str] | None = None,
    project: str | None = None,
) -> RawCapture:
    """Wrap one Apple Calendar event in the universal Input OS envelope."""
    attendee_labels = [
        _person_label(attendee.person.display_name, attendee.person.email)
        for attendee in event.attendees
    ]
    organizer = None
    if event.organizer is not None:
        organizer = _person_label(event.organizer.display_name, event.organizer.email)
    raw_text = "\n".join(
        line
        for line in [
            f"# Calendar Event: {event.title}",
            "",
            f"Source Ref: {event.stable_ref}",
            f"Calendar: {event.calendar_name or '-'}",
            f"Start At: {event.start_at.isoformat()}",
            f"End At: {event.end_at.isoformat() if event.end_at else '-'}",
            f"Location: {event.location or '-'}",
            f"Organizer: {organizer or '-'}",
            f"Attendees: {', '.join(attendee_labels) if attendee_labels else '-'}",
            "",
            "## Notes",
            "",
            (event.notes or "").strip(),
        ]
        if line is not None
    ).strip()
    capture = RawCapture(
        source_type=SourceType.APPLE_CALENDAR_EVENT,
        source_ref=event.stable_ref,
        title_hint=event.title,
        raw_text=raw_text,
        tags=_merge_tags(tags, "calendar", "apple-calendar"),
        project_hint=project,
        people_hint=_people_hints([organizer, *attendee_labels]),
        user_intent=UserIntent.MEETING,
        metadata={
            "apple": {
                "source_kind": "calendar_event",
                "source_mode": event.source_mode,
                "event_id": event.event_id,
                "stable_ref": event.stable_ref,
                "calendar_name": event.calendar_name,
                "start_at": event.start_at.isoformat(),
                "end_at": event.end_at.isoformat() if event.end_at else None,
                "location": event.location,
                "organizer_email": event.organizer.email if event.organizer else None,
                "attendee_emails": [
                    att.person.email for att in event.attendees if att.person.email
                ],
            }
        },
    )
    capture.compute_checksum()
    return capture


def capture_from_next_meeting_context(
    bundle: MeetingMailBundle,
    *,
    tags: list[str] | None = None,
    project: str | None = None,
) -> RawCapture:
    """Create one synthetic capture that bundles next-meeting context and unread attendee mail."""
    event = bundle.event
    title = (
        f"Pre-meeting context: {event.title}"
        if event is not None and event.title
        else "Pre-meeting context"
    )
    sections = [f"# {title}", "", bundle.summary or ""]
    if event is not None:
        sections.extend(
            [
                "",
                "## Meeting",
                "",
                f"Title: {event.title}",
                f"Start At: {event.start_at.isoformat()}",
                f"End At: {event.end_at.isoformat() if event.end_at else '-'}",
                f"Calendar: {event.calendar_name or '-'}",
                f"Location: {event.location or '-'}",
                f"Attendees: {', '.join(bundle.attendee_emails) if bundle.attendee_emails else '-'}",  # noqa: E501
            ]
        )
        if event.notes:
            sections.extend(["", "## Event Notes", "", event.notes.strip()])
    sections.extend(["", "## Unread Attendee Mail", ""])
    if bundle.unread_messages:
        for message in bundle.unread_messages:
            sections.extend(
                [
                    f"### {message.subject or '(no subject)'}",
                    f"From: {_person_label(message.sender.display_name, message.sender.email)}",
                    f"Received At: {message.received_at.isoformat() if message.received_at else '-'}",  # noqa: E501
                    f"Source Ref: {message.stable_ref}",
                    "",
                    (message.body_preview or message.body_text or "").strip(),
                    "",
                ]
            )
    else:
        sections.append("No unread attendee mail found.")
    capture = RawCapture(
        source_type=SourceType.APPLE_MEETING_CONTEXT,
        source_ref=event.stable_ref if event is not None else None,
        title_hint=title,
        raw_text="\n".join(sections).strip(),
        tags=_merge_tags(tags, "meeting-context", "apple-workflow"),
        project_hint=project,
        people_hint=_people_hints(bundle.attendee_emails),
        user_intent=UserIntent.MEETING,
        metadata={
            "apple": {
                "source_kind": "meeting_context",
                "source_mode": bundle.provider,
                "event_id": event.event_id if event is not None else None,
                "event_stable_ref": event.stable_ref if event is not None else None,
                "attendee_emails": list(bundle.attendee_emails),
                "message_ids": [message.message_id for message in bundle.unread_messages],
                "message_refs": [message.stable_ref for message in bundle.unread_messages],
                "unread_count": len(bundle.unread_messages),
            }
        },
    )
    capture.compute_checksum()
    return capture


def _merge_tags(tags: list[str] | None, *extra: str) -> list[str]:
    merged = list(tags or [])
    for tag in extra:
        if tag not in merged:
            merged.append(tag)
    return merged


def _person_label(name: str | None, email: str | None) -> str:
    display = (name or "").strip()
    address = (email or "").strip()
    if display and address and display.lower() != address.lower():
        return f"{display} <{address}>"
    return display or address


def _people_hints(values: Iterable[str | None]) -> list[str]:
    hints: list[str] = []
    for value in values:
        text = (value or "").strip()
        if text and text not in hints:
            hints.append(text)
    return hints
