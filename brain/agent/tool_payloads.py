"""Model-facing payload shaping for chat tool results."""

from __future__ import annotations

from typing import Any

PERSONAL_LIVE_TOOL_NAMES = {
    "apple_calendar_events",
    "apple_calendar_get",
    "apple_calendar_next",
    "apple_day_summary",
    "apple_mail_get",
    "apple_mail_search",
    "apple_next_meeting_unread_mail",
    "apple_recent_attendee_mail",
    "calendar_read",
}

_MAX_MODEL_EVENTS = 15
_MAX_MODEL_DAY_EVENTS = 15
_MAX_MODEL_LOW_SALIENCE_EVENTS = 15
_MAX_MODEL_MESSAGES = 5
_MAX_MODEL_ATTENDEES = 2
_MAX_MODEL_ATTACHMENTS = 5
_MAX_MODEL_PREVIEW_CHARS = 160


def model_facing_tool_output(tool_name: str, result: dict[str, Any]) -> dict[str, Any]:
    """Return the bounded payload injected into the next model turn.

    The event log records the full legacy result before this helper runs. This
    helper only shapes the provider round-trip payload.
    """
    if tool_name in PERSONAL_LIVE_TOOL_NAMES:
        return _compact_personal_live_output(tool_name, result)
    return result


def _compact_personal_live_output(tool_name: str, result: dict[str, Any]) -> dict[str, Any]:
    out = {
        key: value
        for key, value in result.items()
        if key
        in {
            "provider",
            "query",
            "limit",
            "cache_hit",
            "summary",
            "window_start",
            "window_end",
            "briefing",
            "recurrence_limited",
            "attendee_emails",
        }
    }
    if "event" in result:
        out["event"] = _slim_event(result.get("event"))
    if tool_name in {"apple_calendar_get", "apple_calendar_next"} and "event" not in result:
        out.update(_slim_event(result) or {})
    if "events" in result:
        out["event_count"] = len(_list_value(result.get("events")))
        if tool_name != "apple_day_summary":
            out["events"] = _slim_events(result.get("events"), limit=_MAX_MODEL_EVENTS)
    if "actionable_events" in result:
        out["actionable_event_count"] = len(_list_value(result.get("actionable_events")))
        out["actionable_events"] = _slim_events(
            result.get("actionable_events"),
            limit=_MAX_MODEL_DAY_EVENTS,
        )
    if "low_salience_events" in result:
        out["low_salience_event_count"] = len(_list_value(result.get("low_salience_events")))
        out["low_salience_events"] = _slim_events(
            result.get("low_salience_events"),
            limit=_MAX_MODEL_LOW_SALIENCE_EVENTS,
        )
    if "low_salience_reasons" in result:
        out["low_salience_reasons"] = result.get("low_salience_reasons") or {}
    if "messages" in result:
        out["message_count"] = len(_list_value(result.get("messages")))
        out["messages"] = _slim_messages(result.get("messages"))
    if "unread_messages" in result:
        out["unread_message_count"] = len(_list_value(result.get("unread_messages")))
        out["unread_messages"] = _slim_messages(result.get("unread_messages"))
    if tool_name == "apple_mail_get":
        out.update(_slim_message(result))
    if not result:
        out["empty"] = True
    out["_model_payload"] = "compacted"
    return out


def _list_value(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _slim_events(value: Any, *, limit: int) -> list[dict[str, Any]]:
    events = _list_value(value)
    slimmed = [_slim_event(item) for item in events[:limit]]
    if len(events) > limit:
        slimmed.append({"omitted_events": len(events) - limit})
    return slimmed


def _slim_messages(value: Any) -> list[dict[str, Any]]:
    messages = _list_value(value)
    slimmed = [_slim_message(item) for item in messages[:_MAX_MODEL_MESSAGES]]
    if len(messages) > _MAX_MODEL_MESSAGES:
        slimmed.append({"omitted_messages": len(messages) - _MAX_MODEL_MESSAGES})
    return slimmed


def _slim_event(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    attendees = _list_value(value.get("attendees"))
    slim: dict[str, Any] = {
        "event_id": value.get("event_id"),
        "stable_ref": value.get("stable_ref"),
        "calendar_name": value.get("calendar_name"),
        "title": value.get("title"),
        "start_at": value.get("start_at"),
        "end_at": value.get("end_at"),
        "all_day": value.get("all_day"),
        "location": value.get("location"),
        "organizer": _slim_person(value.get("organizer")),
        "attendee_count": len(attendees),
        "attendees": [_slim_attendee(item) for item in attendees[:_MAX_MODEL_ATTENDEES]],
    }
    if len(attendees) > _MAX_MODEL_ATTENDEES:
        slim["omitted_attendees"] = len(attendees) - _MAX_MODEL_ATTENDEES
    notes = _truncate_text(value.get("notes"), _MAX_MODEL_PREVIEW_CHARS)
    if notes:
        slim["notes_preview"] = notes
    return {key: item for key, item in slim.items() if item not in (None, "", [])}


def _slim_message(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {"value": _truncate_text(value, _MAX_MODEL_PREVIEW_CHARS)}
    body_preview = value.get("body_preview") or value.get("body_text") or ""
    attachments = _list_value(value.get("attachments"))
    slim: dict[str, Any] = {
        "message_id": value.get("message_id"),
        "stable_ref": value.get("stable_ref"),
        "mailbox": value.get("mailbox"),
        "subject": value.get("subject"),
        "sender": _slim_person(value.get("sender")),
        "received_at": value.get("received_at"),
        "sent_at": value.get("sent_at"),
        "unread": value.get("unread"),
        "flagged": value.get("flagged"),
        "body_preview": _truncate_text(body_preview, _MAX_MODEL_PREVIEW_CHARS),
        "attachment_count": len(attachments),
        "attachments": [
            {
                "name": item.get("name"),
                "mime_type": item.get("mime_type"),
                "size_bytes": item.get("size_bytes"),
            }
            for item in attachments[:_MAX_MODEL_ATTACHMENTS]
            if isinstance(item, dict)
        ],
    }
    if len(attachments) > _MAX_MODEL_ATTACHMENTS:
        slim["omitted_attachments"] = len(attachments) - _MAX_MODEL_ATTACHMENTS
    return {key: item for key, item in slim.items() if item not in (None, "", [])}


def _slim_attendee(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {"value": _truncate_text(value, 120)}
    slim = _slim_person(value.get("person"))
    if value.get("organizer"):
        slim["organizer"] = True
    if value.get("optional"):
        slim["optional"] = True
    if value.get("status"):
        slim["status"] = value.get("status")
    return slim


def _slim_person(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    return {
        key: item
        for key, item in {
            "display_name": value.get("display_name"),
            "email": value.get("email"),
        }.items()
        if item
    }


def _truncate_text(value: Any, limit: int) -> str:
    raw = str(value or "")
    if len(raw) <= limit:
        return raw
    return raw[: max(0, limit - 3)] + "..."
