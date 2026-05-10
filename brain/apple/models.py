"""Normalized local Apple data models for mail, calendar, and reminders access."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


ProviderMode = Literal["native", "mcp", "fallback"]
ProviderState = Literal["ok", "degraded", "unavailable"]
IssueSeverity = Literal["info", "warning", "error"]


class LocalPerson(BaseModel):
    display_name: str | None = None
    email: str | None = None


class LocalAttendee(BaseModel):
    person: LocalPerson
    role: str | None = None
    status: str | None = None
    organizer: bool = False
    optional: bool = False


class LocalAttachmentRef(BaseModel):
    name: str
    mime_type: str | None = None
    size_bytes: int | None = None
    local_path: str | None = None


class LocalMailAccount(BaseModel):
    account_id: str
    name: str
    provider_hint: str | None = None
    synced: bool | None = None


class LocalMailbox(BaseModel):
    mailbox_id: str
    account_id: str | None = None
    account_name: str | None = None
    name: str
    full_name: str | None = None
    unread_count: int | None = None
    message_count: int | None = None


class LocalMailMessage(BaseModel):
    message_id: str
    stable_ref: str
    account_id: str | None = None
    account_name: str | None = None
    mailbox: str | None = None
    subject: str = ""
    sender: LocalPerson = Field(default_factory=LocalPerson)
    to: list[LocalPerson] = Field(default_factory=list)
    cc: list[LocalPerson] = Field(default_factory=list)
    received_at: datetime | None = None
    sent_at: datetime | None = None
    unread: bool = False
    flagged: bool = False
    body_preview: str = ""
    body_text: str | None = None
    attachments: list[LocalAttachmentRef] = Field(default_factory=list)
    source_mode: ProviderMode


class LocalCalendar(BaseModel):
    calendar_id: str
    name: str
    account_name: str | None = None


class LocalCalendarEvent(BaseModel):
    event_id: str
    stable_ref: str
    calendar_id: str | None = None
    calendar_name: str | None = None
    title: str
    start_at: datetime
    end_at: datetime | None = None
    location: str | None = None
    notes: str | None = None
    attendees: list[LocalAttendee] = Field(default_factory=list)
    organizer: LocalPerson | None = None
    all_day: bool = False
    source_mode: ProviderMode


class LocalReminder(BaseModel):
    reminder_id: str
    stable_ref: str
    list_name: str | None = None
    title: str
    notes: str | None = None
    due_at: datetime | None = None
    completed: bool = False
    completed_at: datetime | None = None
    source_mode: ProviderMode


class HealthIssue(BaseModel):
    code: str
    severity: IssueSeverity
    message: str
    remediation: str | None = None


class ProviderHealth(BaseModel):
    provider: ProviderMode
    selected: bool = False
    state: ProviderState = "ok"
    is_macos: bool = False
    mail_app_found: bool = False
    calendar_app_found: bool = False
    reminders_app_found: bool = False
    automation_available: bool = False
    mail_accounts_found: int = 0
    calendar_count: int = 0
    exchange_like_accounts_found: int = 0
    mail_index_ready: bool | None = None
    issues: list[HealthIssue] = Field(default_factory=list)
    metadata: dict[str, str | int | bool | None] = Field(default_factory=dict)


class LocalSyncStatus(BaseModel):
    provider: ProviderMode
    healthy: bool = False
    health: ProviderHealth


class AppleMailSearchResult(BaseModel):
    provider: ProviderMode
    messages: list[LocalMailMessage] = Field(default_factory=list)
    query: str = ""
    limit: int = 20
    cache_hit: bool = False


class AppleEventListResult(BaseModel):
    provider: ProviderMode
    events: list[LocalCalendarEvent] = Field(default_factory=list)


class MeetingMailBundle(BaseModel):
    provider: ProviderMode
    event: LocalCalendarEvent | None = None
    attendee_emails: list[str] = Field(default_factory=list)
    unread_messages: list[LocalMailMessage] = Field(default_factory=list)
    summary: str | None = None


class DayMailSummary(BaseModel):
    provider: ProviderMode
    window_start: datetime
    window_end: datetime
    events: list[LocalCalendarEvent] = Field(default_factory=list)
    actionable_events: list[LocalCalendarEvent] = Field(default_factory=list)
    low_salience_events: list[LocalCalendarEvent] = Field(default_factory=list)
    low_salience_reasons: dict[str, str] = Field(default_factory=dict)
    unread_messages: list[LocalMailMessage] = Field(default_factory=list)
    summary: str
