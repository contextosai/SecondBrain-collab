"""Local MCP-backed Apple data provider."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from brain.adapters.mcp import MCPHost
from brain.apple.models import (
    HealthIssue,
    LocalAttendee,
    LocalCalendarEvent,
    LocalMailbox,
    LocalMailMessage,
    LocalPerson,
    LocalReminder,
    ProviderHealth,
)
from brain.apple.providers.base import AppleDataProvider, AppleProviderError


class MCPAppleDataProvider(AppleDataProvider):
    provider_name = "mcp"

    def __init__(
        self,
        *,
        host: MCPHost,
        server_name: str,
    ) -> None:
        self.host = host
        self.server_name = server_name

    def health(self) -> ProviderHealth:
        try:
            tools = self.host.list_tools(self.server_name).get(self.server_name, [])
        except (ValueError, Exception):
            tools = []
        tool_names = {tool.name for tool in tools}
        issues: list[HealthIssue] = []
        if not tool_names:
            issues.append(
                HealthIssue(
                    code="mcp_server_unavailable",
                    severity="error",
                    message=f"Apple MCP server {self.server_name} is not reachable or exposes no tools.",  # noqa: E501
                    remediation="Start the local Apple MCP server or fix its stdio/transport config.",  # noqa: E501
                )
            )
        elif not any(name in tool_names for name in _MAIL_SEARCH_TOOL_CANDIDATES):
            issues.append(
                HealthIssue(
                    code="mail_search_missing",
                    severity="warning",
                    message=f"Apple MCP server {self.server_name} does not expose a recognized mail search tool.",  # noqa: E501
                    remediation="Expose search_mail/apple_mail_search or use the native provider.",
                )
            )
        state = "ok" if not any(issue.severity == "error" for issue in issues) else "unavailable"
        return ProviderHealth(
            provider="mcp",
            selected=False,
            state=state,
            is_macos=True,
            mail_app_found=True,
            calendar_app_found=True,
            reminders_app_found=True,
            automation_available=True,
            issues=issues,
            metadata={"server_name": self.server_name, "tool_count": len(tool_names)},
        )

    def list_mailboxes(self, *, account: str | None = None) -> list[LocalMailbox]:
        payload = self._call_first(
            _MAILBOX_TOOL_CANDIDATES,
            {"account": account},
        )
        return [
            LocalMailbox(
                mailbox_id=str(item.get("mailbox_id") or item.get("id") or ""),
                account_id=str(item.get("account_id") or "") or None,
                account_name=str(item.get("account_name") or "") or None,
                name=str(item.get("name") or ""),
                full_name=str(item.get("full_name") or "") or None,
                unread_count=_int_or_none(item.get("unread_count")),
                message_count=_int_or_none(item.get("message_count")),
            )
            for item in payload.get("mailboxes", [])
            if isinstance(item, dict)
        ]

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
    ) -> list[LocalMailMessage]:
        payload = self._call_first(
            _MAIL_SEARCH_TOOL_CANDIDATES,
            {
                "query": query,
                "account": account,
                "mailbox": mailbox,
                "unread_only": unread_only,
                "flagged_only": flagged_only,
                "sender": sender,
                "subject": subject,
                "date_from": date_from.isoformat() if date_from else None,
                "date_to": date_to.isoformat() if date_to else None,
                "limit": limit,
            },
        )
        return [
            _mail_message_from_payload(item)
            for item in payload.get("messages", [])
            if isinstance(item, dict)
        ]

    def get_message(self, identifier: str) -> LocalMailMessage | None:
        payload = self._call_first(_MESSAGE_TOOL_CANDIDATES, {"identifier": identifier})
        message = payload.get("message")
        if not isinstance(message, dict):
            return None
        return _mail_message_from_payload(message)

    def list_upcoming_events(
        self,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        calendar_names: list[str] | None = None,
        limit: int = 20,
    ) -> list[LocalCalendarEvent]:
        payload = self._call_first(
            _EVENT_LIST_TOOL_CANDIDATES,
            {
                "start": (start or datetime.now(UTC)).isoformat(),
                "end": (end or (datetime.now(UTC) + timedelta(days=14))).isoformat(),
                "calendar_names": calendar_names or [],
                "limit": limit,
            },
        )
        return [
            _calendar_event_from_payload(item)
            for item in payload.get("events", [])
            if isinstance(item, dict)
        ]

    def get_next_meeting(self, *, now: datetime | None = None) -> LocalCalendarEvent | None:
        payload = self._call_first(
            _NEXT_EVENT_TOOL_CANDIDATES,
            {"now": (now or datetime.now(UTC)).isoformat()},
        )
        event = payload.get("event")
        if isinstance(event, dict):
            return _calendar_event_from_payload(event)
        events = payload.get("events", [])
        if isinstance(events, list) and events and isinstance(events[0], dict):
            return _calendar_event_from_payload(events[0])
        return None

    def get_event(self, identifier: str) -> LocalCalendarEvent | None:
        payload = self._call_first(_EVENT_GET_TOOL_CANDIDATES, {"identifier": identifier})
        event = payload.get("event")
        if not isinstance(event, dict):
            return None
        return _calendar_event_from_payload(event)

    def get_event_attendees(self, identifier: str) -> list[str]:
        payload = self._call_first(_EVENT_ATTENDEE_TOOL_CANDIDATES, {"identifier": identifier})
        attendees = payload.get("attendees", [])
        if isinstance(attendees, list):
            return [
                str(item.get("email") if isinstance(item, dict) else item)
                for item in attendees
                if item
            ]
        event = payload.get("event")
        if isinstance(event, dict):
            return [
                str(item.get("email") or "")
                for item in event.get("attendees", [])
                if isinstance(item, dict) and item.get("email")
            ]
        return []

    def list_reminders(
        self,
        *,
        list_names: list[str] | None = None,
        include_completed: bool = False,
        due_before: datetime | None = None,
        limit: int = 20,
    ) -> list[LocalReminder]:
        payload = self._call_first(
            _REMINDER_LIST_TOOL_CANDIDATES,
            {
                "list_names": list_names or [],
                "include_completed": include_completed,
                "due_before": due_before.isoformat() if due_before else None,
                "limit": limit,
            },
        )
        return [
            _reminder_from_payload(item)
            for item in payload.get("reminders", [])
            if isinstance(item, dict)
        ]

    def get_reminder(self, identifier: str) -> LocalReminder | None:
        payload = self._call_first(_REMINDER_GET_TOOL_CANDIDATES, {"identifier": identifier})
        reminder = payload.get("reminder")
        if not isinstance(reminder, dict):
            return None
        return _reminder_from_payload(reminder)

    def _call_first(self, candidates: tuple[str, ...], arguments: dict[str, Any]) -> dict[str, Any]:
        errors: list[str] = []
        for tool_name in candidates:
            result = self.host.call_tool(
                server=self.server_name, tool_name=tool_name, arguments=arguments
            )
            if result.ok:
                return result.output if isinstance(result.output, dict) else {}
            errors.append(f"{tool_name}:{result.error_code or 'MCP_CALL_FAILED'}")
        raise AppleProviderError(
            f"Apple MCP provider failed for server {self.server_name}: {', '.join(errors) or 'no candidate tools'}"  # noqa: E501
        )


_MAIL_SEARCH_TOOL_CANDIDATES = ("search_mail", "apple_mail_search")
_MESSAGE_TOOL_CANDIDATES = ("get_message", "apple_get_message")
_MAILBOX_TOOL_CANDIDATES = ("list_mailboxes", "apple_list_mailboxes")
_EVENT_LIST_TOOL_CANDIDATES = ("list_upcoming_events", "apple_list_upcoming_events")
_NEXT_EVENT_TOOL_CANDIDATES = ("get_next_meeting", "apple_get_next_meeting")
_EVENT_GET_TOOL_CANDIDATES = ("get_event", "apple_get_event")
_EVENT_ATTENDEE_TOOL_CANDIDATES = ("get_event_attendees", "apple_get_event_attendees")
_REMINDER_LIST_TOOL_CANDIDATES = ("list_reminders", "apple_list_reminders")
_REMINDER_GET_TOOL_CANDIDATES = ("get_reminder", "apple_get_reminder")


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _mail_message_from_payload(payload: dict[str, Any]) -> LocalMailMessage:
    sender = payload.get("sender", {})
    if isinstance(sender, dict):
        sender_person = LocalPerson(
            display_name=str(sender.get("display_name") or sender.get("name") or "") or None,
            email=str(sender.get("email") or "") or None,
        )
    else:
        sender_person = LocalPerson(
            display_name=str(sender or "") or None, email=str(sender or "") or None
        )
    return LocalMailMessage(
        message_id=str(payload.get("message_id") or payload.get("id") or ""),
        stable_ref=str(
            payload.get("stable_ref") or payload.get("message_id") or payload.get("id") or ""
        ),
        account_id=str(payload.get("account_id") or "") or None,
        account_name=str(payload.get("account_name") or "") or None,
        mailbox=str(payload.get("mailbox") or "") or None,
        subject=str(payload.get("subject") or ""),
        sender=sender_person,
        received_at=_parse_dt(payload.get("received_at")),
        sent_at=_parse_dt(payload.get("sent_at")),
        unread=bool(payload.get("unread", False)),
        flagged=bool(payload.get("flagged", False)),
        body_preview=str(payload.get("body_preview") or ""),
        body_text=str(payload.get("body_text") or "") or None,
        source_mode="mcp",
    )


def _calendar_event_from_payload(payload: dict[str, Any]) -> LocalCalendarEvent:
    attendees = []
    for raw in payload.get("attendees", []):
        if not isinstance(raw, dict):
            continue
        attendees.append(
            LocalAttendee(
                person=LocalPerson(
                    display_name=str(raw.get("display_name") or raw.get("name") or "") or None,
                    email=str(raw.get("email") or "") or None,
                ),
                status=str(raw.get("status") or "") or None,
                organizer=bool(raw.get("organizer", False)),
                optional=bool(raw.get("optional", False)),
            )
        )
    return LocalCalendarEvent(
        event_id=str(payload.get("event_id") or payload.get("id") or ""),
        stable_ref=str(
            payload.get("stable_ref") or payload.get("event_id") or payload.get("id") or ""
        ),
        calendar_id=str(payload.get("calendar_id") or "") or None,
        calendar_name=str(payload.get("calendar_name") or "") or None,
        title=str(payload.get("title") or ""),
        start_at=_parse_dt(payload.get("start_at")) or datetime.now(UTC),
        end_at=_parse_dt(payload.get("end_at")),
        location=str(payload.get("location") or "") or None,
        notes=str(payload.get("notes") or "") or None,
        attendees=attendees,
        source_mode="mcp",
    )


def _reminder_from_payload(payload: dict[str, Any]) -> LocalReminder:
    return LocalReminder(
        reminder_id=str(
            payload.get("reminder_id") or payload.get("reminderId") or payload.get("id") or ""
        ),
        stable_ref=str(
            payload.get("stable_ref") or payload.get("stableRef") or payload.get("id") or ""
        ),
        list_name=str(payload.get("list_name") or payload.get("listName") or "") or None,
        title=str(payload.get("title") or payload.get("name") or ""),
        notes=str(payload.get("notes") or payload.get("body") or "") or None,
        due_at=_parse_dt(payload.get("due_at") or payload.get("dueAt")),
        completed=bool(payload.get("completed", False)),
        completed_at=_parse_dt(payload.get("completed_at") or payload.get("completedAt")),
        source_mode="mcp",
    )
