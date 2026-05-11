"""High-level service for local Apple Mail/Calendar access."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any, Callable, TypeVar

from brain.adapters.mcp import MCPHost
from brain.adapters.mcp.transports import StdioMCPTransport, StreamableHTTPMCPTransport
from brain.apple.index_store import AppleMailIndexStore
from brain.apple.models import (
    AppleEventListResult,
    AppleMailSearchResult,
    DayMailSummary,
    LocalCalendarEvent,
    LocalMailbox,
    LocalMailMessage,
    LocalReminder,
    MeetingMailBundle,
    ProviderHealth,
)
from brain.apple.providers import (
    AppleDataProvider,
    AppleProviderError,
    FallbackAppleProvider,
    MCPAppleDataProvider,
    NativeAppleDataProvider,
)
from brain.config import Settings
from brain.runtime import ToolResult
from brain.state import EventLog

T = TypeVar("T")


class AppleIntegrationService:
    """Select and orchestrate Apple data providers."""

    def __init__(
        self,
        *,
        settings: Settings,
        event_log: EventLog | None = None,
        mcp_host: MCPHost | None = None,
        native_provider: AppleDataProvider | None = None,
        mcp_provider: AppleDataProvider | None = None,
        index_store: AppleMailIndexStore | None = None,
    ) -> None:
        self.settings = settings
        self.event_log = event_log
        self._mcp_host = mcp_host
        self._native_provider_override = native_provider
        self._mcp_provider_override = mcp_provider
        self._index_store = index_store or AppleMailIndexStore(settings.paths.db_path)

    def health(self) -> ProviderHealth:
        selected = self._select_provider()
        health = selected.health()
        return health.model_copy(update={"selected": True})

    def list_mailboxes(self, *, account: str | None = None) -> list[LocalMailbox]:
        started = time.perf_counter()
        provider, mailboxes, attempts = self._run_provider_operation(
            lambda selected: selected.list_mailboxes(account=account)
        )
        self._log(
            operation="list_mailboxes",
            provider=provider.provider_name,
            status="completed",
            started=started,
            inputs={"account": account},
            outputs={
                "result_count": len(mailboxes),
                "provider_attempts": attempts,
                "fallback_activated": len(attempts) > 1,
            },
        )
        return mailboxes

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
    ) -> AppleMailSearchResult:
        started = time.perf_counter()
        if self.settings.apple.local_index_enabled and query.strip():
            cached = self._index_store.search(
                query,
                account=account,
                mailbox=mailbox,
                unread_only=unread_only,
                flagged_only=flagged_only,
                sender=sender,
                subject=subject,
                date_from=date_from,
                date_to=date_to,
                limit=limit,
            )
            if cached:
                self._log(
                    operation="search_mail",
                    provider="local_index",
                    status="completed",
                    started=started,
                    inputs={
                        "query": query,
                        "account": account,
                        "mailbox": mailbox,
                        "unread_only": unread_only,
                        "flagged_only": flagged_only,
                        "sender": sender,
                        "subject": subject,
                        "limit": limit,
                        "cache_hit": True,
                    },
                    outputs={
                        "result_count": len(cached),
                        "provider_attempts": ["local_index"],
                        "fallback_activated": False,
                    },
                )
                return AppleMailSearchResult(
                    provider=self._configured_provider_mode(),
                    messages=cached,
                    query=query,
                    limit=limit,
                    cache_hit=True,
                )
        provider, messages, attempts = self._run_provider_operation(
            lambda selected: selected.search_mail(
                query,
                account=account,
                mailbox=mailbox,
                unread_only=unread_only,
                flagged_only=flagged_only,
                sender=sender,
                subject=subject,
                date_from=date_from,
                date_to=date_to,
                limit=limit,
            )
        )
        if self.settings.apple.local_index_enabled:
            self._index_store.upsert_messages(messages)
        self._log(
            operation="search_mail",
            provider=provider.provider_name,
            status="completed",
            started=started,
            inputs={
                "query": query,
                "account": account,
                "mailbox": mailbox,
                "unread_only": unread_only,
                "flagged_only": flagged_only,
                "sender": sender,
                "subject": subject,
                "limit": limit,
                "cache_hit": False,
            },
            outputs={
                "result_count": len(messages),
                "provider_attempts": attempts,
                "fallback_activated": len(attempts) > 1,
            },
        )
        return AppleMailSearchResult(
            provider=self._provider_mode(provider),
            messages=messages,
            query=query,
            limit=limit,
            cache_hit=False,
        )

    def find_flagged_mail(
        self,
        *,
        days: int = 14,
        account: str | None = None,
        mailbox: str | None = None,
        limit: int = 20,
    ) -> AppleMailSearchResult:
        since = datetime.now(UTC) - timedelta(days=days)
        return self.search_mail(
            "",
            account=account,
            mailbox=mailbox,
            flagged_only=True,
            date_from=since,
            limit=limit,
        )

    def search_local_mail_index(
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
    ) -> AppleMailSearchResult:
        started = time.perf_counter()
        messages = self._index_store.search(
            query,
            account=account,
            mailbox=mailbox,
            unread_only=unread_only,
            flagged_only=flagged_only,
            sender=sender,
            subject=subject,
            date_from=date_from,
            date_to=date_to,
            limit=limit,
        )
        self._log(
            operation="search_local_mail_index",
            provider="local_index",
            status="completed",
            started=started,
            inputs={
                "query": query,
                "account": account,
                "mailbox": mailbox,
                "unread_only": unread_only,
                "flagged_only": flagged_only,
                "sender": sender,
                "subject": subject,
                "limit": limit,
            },
            outputs={
                "result_count": len(messages),
                "provider_attempts": ["local_index"],
                "fallback_activated": False,
            },
        )
        return AppleMailSearchResult(
            provider=self._configured_provider_mode(),
            messages=messages,
            query=query,
            limit=limit,
            cache_hit=True,
        )

    def find_flagged_mail_local_index(
        self,
        *,
        days: int = 14,
        account: str | None = None,
        mailbox: str | None = None,
        limit: int = 20,
    ) -> AppleMailSearchResult:
        since = datetime.now(UTC) - timedelta(days=days)
        return self.search_local_mail_index(
            "",
            account=account,
            mailbox=mailbox,
            flagged_only=True,
            date_from=since,
            limit=limit,
        )

    def get_message(self, identifier: str) -> LocalMailMessage | None:
        started = time.perf_counter()
        if self.settings.apple.local_index_enabled:
            cached = self._index_store.get(identifier)
            if cached is not None:
                self._log(
                    operation="get_message",
                    provider="local_index",
                    status="completed",
                    started=started,
                    inputs={"identifier": identifier},
                    outputs={"found": True, "cache_hit": True},
                )
                return cached
        provider, message, attempts = self._run_provider_operation(
            lambda selected: selected.get_message(identifier)
        )
        if message is not None and self.settings.apple.local_index_enabled:
            self._index_store.upsert_messages([message])
        self._log(
            operation="get_message",
            provider=provider.provider_name,
            status="completed",
            started=started,
            inputs={"identifier": identifier},
            outputs={
                "found": message is not None,
                "cache_hit": False,
                "provider_attempts": attempts,
                "fallback_activated": len(attempts) > 1,
            },
        )
        return message

    def get_indexed_message(self, identifier: str) -> LocalMailMessage | None:
        started = time.perf_counter()
        message = self._index_store.get(identifier)
        self._log(
            operation="get_indexed_message",
            provider="local_index",
            status="completed",
            started=started,
            inputs={"identifier": identifier},
            outputs={"found": message is not None, "cache_hit": True},
        )
        return message

    def list_upcoming_events(
        self,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        calendar_names: list[str] | None = None,
        limit: int = 20,
    ) -> AppleEventListResult:
        started = time.perf_counter()
        provider, events, attempts = self._run_provider_operation(
            lambda selected: selected.list_upcoming_events(
                start=start,
                end=end,
                calendar_names=calendar_names,
                limit=limit,
            )
        )
        self._log(
            operation="list_upcoming_events",
            provider=provider.provider_name,
            status="completed",
            started=started,
            inputs={
                "start": start.isoformat() if start else None,
                "end": end.isoformat() if end else None,
                "calendar_names": calendar_names or [],
                "limit": limit,
            },
            outputs={
                "result_count": len(events),
                "provider_attempts": attempts,
                "fallback_activated": len(attempts) > 1,
            },
        )
        return AppleEventListResult(provider=self._provider_mode(provider), events=events)

    def get_next_meeting(self, *, now: datetime | None = None) -> LocalCalendarEvent | None:
        started = time.perf_counter()
        provider, event, attempts = self._run_provider_operation(
            lambda selected: selected.get_next_meeting(now=now)
        )
        self._log(
            operation="get_next_meeting",
            provider=provider.provider_name,
            status="completed",
            started=started,
            inputs={"now": now.isoformat() if now else None},
            outputs={
                "found": event is not None,
                "provider_attempts": attempts,
                "fallback_activated": len(attempts) > 1,
            },
        )
        return event

    def get_event(self, identifier: str) -> LocalCalendarEvent | None:
        started = time.perf_counter()
        provider, event, attempts = self._run_provider_operation(
            lambda selected: selected.get_event(identifier)
        )
        self._log(
            operation="get_event",
            provider=provider.provider_name,
            status="completed",
            started=started,
            inputs={"identifier": identifier},
            outputs={
                "found": event is not None,
                "provider_attempts": attempts,
                "fallback_activated": len(attempts) > 1,
            },
        )
        return event

    def get_event_attendees(self, identifier: str) -> list[str]:
        started = time.perf_counter()
        provider, attendees, attempts = self._run_provider_operation(
            lambda selected: selected.get_event_attendees(identifier)
        )
        self._log(
            operation="get_event_attendees",
            provider=provider.provider_name,
            status="completed",
            started=started,
            inputs={"identifier": identifier},
            outputs={
                "result_count": len(attendees),
                "provider_attempts": attempts,
                "fallback_activated": len(attempts) > 1,
            },
        )
        return attendees

    def list_open_reminders(
        self,
        *,
        list_names: list[str] | None = None,
        due_before: datetime | None = None,
        limit: int = 20,
    ) -> list[LocalReminder]:
        started = time.perf_counter()
        provider, reminders, attempts = self._run_provider_operation(
            lambda selected: selected.list_reminders(
                list_names=list_names,
                include_completed=False,
                due_before=due_before,
                limit=limit,
            )
        )
        self._log(
            operation="list_open_reminders",
            provider=provider.provider_name,
            status="completed",
            started=started,
            inputs={
                "list_names": list_names or [],
                "due_before": due_before.isoformat() if due_before else None,
                "limit": limit,
            },
            outputs={
                "result_count": len(reminders),
                "provider_attempts": attempts,
                "fallback_activated": len(attempts) > 1,
            },
        )
        return reminders

    def list_recently_completed_reminders(
        self,
        *,
        list_names: list[str] | None = None,
        completed_since: datetime | None = None,
        limit: int = 20,
    ) -> list[LocalReminder]:
        started = time.perf_counter()
        provider, reminders, attempts = self._run_provider_operation(
            lambda selected: selected.list_reminders(
                list_names=list_names,
                include_completed=True,
                due_before=completed_since,
                limit=limit,
            )
        )
        completed = [item for item in reminders if item.completed][:limit]
        self._log(
            operation="list_recently_completed_reminders",
            provider=provider.provider_name,
            status="completed",
            started=started,
            inputs={
                "list_names": list_names or [],
                "completed_since": completed_since.isoformat() if completed_since else None,
                "limit": limit,
            },
            outputs={
                "result_count": len(completed),
                "provider_attempts": attempts,
                "fallback_activated": len(attempts) > 1,
            },
        )
        return completed

    def get_reminder(self, identifier: str) -> LocalReminder | None:
        started = time.perf_counter()
        provider, reminder, attempts = self._run_provider_operation(
            lambda selected: selected.get_reminder(identifier)
        )
        self._log(
            operation="get_reminder",
            provider=provider.provider_name,
            status="completed",
            started=started,
            inputs={"identifier": identifier},
            outputs={
                "found": reminder is not None,
                "provider_attempts": attempts,
                "fallback_activated": len(attempts) > 1,
            },
        )
        return reminder

    def find_unread_from_attendees(
        self,
        *,
        event_id: str | None = None,
        attendee_emails: list[str] | None = None,
        lookback_days: int | None = None,
    ) -> list[LocalMailMessage]:
        started = time.perf_counter()
        attendees = list(attendee_emails or [])
        if event_id and not attendees:
            _provider, attendees, _attempts = self._run_provider_operation(
                lambda selected: selected.get_event_attendees(event_id)
            )
        since = datetime.now(UTC) - timedelta(
            days=lookback_days or self.settings.apple.unread_lookback_days
        )
        matches: list[LocalMailMessage] = []
        seen: set[str] = set()
        provider_attempts: list[str] = []
        provider_name = self._select_provider().provider_name
        for email in attendees:
            provider, messages, attempts = self._run_provider_operation(
                lambda selected, attendee_email=email: selected.search_mail(
                    "",
                    sender=attendee_email,
                    unread_only=True,
                    date_from=since,
                    limit=self.settings.apple.default_limit,
                )
            )
            provider_name = provider.provider_name
            for attempted in attempts:
                if attempted not in provider_attempts:
                    provider_attempts.append(attempted)
            for message in messages:
                if message.message_id in seen:
                    continue
                seen.add(message.message_id)
                matches.append(message)
        matches = sorted(
            matches,
            key=lambda item: item.received_at or datetime.min.replace(tzinfo=UTC),
            reverse=True,
        )
        self._log(
            operation="find_unread_from_attendees",
            provider=provider_name,
            status="completed",
            started=started,
            inputs={
                "event_id": event_id,
                "attendee_count": len(attendees),
                "lookback_days": lookback_days or self.settings.apple.unread_lookback_days,
            },
            outputs={
                "result_count": len(matches),
                "provider_attempts": provider_attempts or [provider_name],
                "fallback_activated": len(provider_attempts) > 1,
            },
        )
        return matches

    def get_next_meeting_and_related_unread_emails(self) -> MeetingMailBundle:
        started = time.perf_counter()
        provider, event, attempts = self._run_provider_operation(
            lambda selected: selected.get_next_meeting()
        )
        attendee_emails = _attendee_emails(event) if event is not None else []
        unread = self.find_unread_from_attendees(
            attendee_emails=attendee_emails,
            lookback_days=self.settings.apple.unread_lookback_days,
        )
        summary = _bundle_summary(event, unread)
        self._log(
            operation="next_meeting_unread_mail",
            provider=provider.provider_name,
            status="completed",
            started=started,
            inputs={"lookback_days": self.settings.apple.unread_lookback_days},
            outputs={
                "has_event": event is not None,
                "attendee_count": len(attendee_emails),
                "unread_count": len(unread),
                "provider_attempts": attempts,
                "fallback_activated": len(attempts) > 1,
            },
        )
        return MeetingMailBundle(
            provider=self._provider_mode(provider),
            event=event,
            attendee_emails=attendee_emails,
            unread_messages=unread,
            summary=summary,
        )

    def summarize_upcoming_day_with_actionable_mail(self) -> DayMailSummary:
        started = time.perf_counter()
        window_start = datetime.now(UTC)
        window_end = window_start + timedelta(days=1)
        provider, events, attempts = self._run_provider_operation(
            lambda selected: selected.list_upcoming_events(
                start=window_start,
                end=window_end,
                limit=self.settings.apple.default_limit,
            )
        )
        actionable_events, low_salience_events, low_salience_reasons = _partition_day_events(events)
        attendee_emails = sorted(
            {email for event in actionable_events for email in _attendee_emails(event)}
        )
        unread_messages = self.find_unread_from_attendees(
            attendee_emails=attendee_emails,
            lookback_days=self.settings.apple.unread_lookback_days,
        )
        summary_parts = [
            f"{len(actionable_events)} actionable event(s) in the next day",
            f"{len(unread_messages)} unread message(s) from attendees",
        ]
        if low_salience_events:
            summary_parts.append(
                f"{len(low_salience_events)} low-salience all-day event(s) suppressed"
            )
        summary = "; ".join(summary_parts) + "."
        self._log(
            operation="summarize_upcoming_day_with_actionable_mail",
            provider=provider.provider_name,
            status="completed",
            started=started,
            inputs={"window_hours": 24},
            outputs={
                "event_count": len(events),
                "actionable_event_count": len(actionable_events),
                "low_salience_event_count": len(low_salience_events),
                "unread_count": len(unread_messages),
                "provider_attempts": attempts,
                "fallback_activated": len(attempts) > 1,
            },
        )
        return DayMailSummary(
            provider=self._provider_mode(provider),
            window_start=window_start,
            window_end=window_end,
            events=events,
            actionable_events=actionable_events,
            low_salience_events=low_salience_events,
            low_salience_reasons=low_salience_reasons,
            unread_messages=unread_messages,
            summary=summary,
        )

    def find_recent_mail_from_calendar_attendees(self, *, days: int = 14) -> list[LocalMailMessage]:
        started = time.perf_counter()
        now = datetime.now(UTC)
        provider, events, attempts = self._run_provider_operation(
            lambda selected: selected.list_upcoming_events(
                start=now - timedelta(days=days),
                end=now + timedelta(days=1),
                limit=self.settings.apple.default_limit,
            )
        )
        attendee_emails = sorted({email for event in events for email in _attendee_emails(event)})
        messages = self.find_unread_from_attendees(
            attendee_emails=attendee_emails, lookback_days=days
        )
        self._log(
            operation="find_recent_mail_from_calendar_attendees",
            provider=provider.provider_name,
            status="completed",
            started=started,
            inputs={
                "days": days,
                "event_count": len(events),
                "attendee_count": len(attendee_emails),
            },
            outputs={
                "result_count": len(messages),
                "provider_attempts": attempts,
                "fallback_activated": len(attempts) > 1,
            },
        )
        return messages

    def index_status(self) -> dict[str, Any]:
        payload = self._index_store.status()
        payload["enabled"] = bool(self.settings.apple.local_index_enabled)
        return payload

    def rebuild_local_mail_index(
        self,
        *,
        days: int = 30,
        account: str | None = None,
        mailbox: str | None = None,
        limit_per_mailbox: int = 200,
        timeout_seconds: int | None = None,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        provider = self._provider_for_rebuild(timeout_seconds=timeout_seconds)
        since = datetime.now(UTC) - timedelta(days=days)
        mailboxes = []
        provider_attempts = [provider.provider_name]
        if mailbox:
            mailboxes = [{"account_name": account, "name": mailbox}]
        else:
            _provider, listed_mailboxes, mailbox_attempts = self._run_provider_operation(
                lambda selected: selected.list_mailboxes(account=account),
                providers=[provider],
            )
            provider = _provider
            provider_attempts = list(mailbox_attempts)
            mailboxes = [
                {"account_name": item.account_name, "name": item.name} for item in listed_mailboxes
            ]
        total_scanned = 0
        total_upserted = 0
        for row in mailboxes:
            _provider, messages, attempts = self._run_provider_operation(
                lambda selected, current_row=row: selected.search_mail(
                    "",
                    account=current_row.get("account_name"),
                    mailbox=current_row.get("name"),
                    date_from=since,
                    limit=limit_per_mailbox,
                ),
                providers=[provider],
            )
            provider = _provider
            for attempted in attempts:
                if attempted not in provider_attempts:
                    provider_attempts.append(attempted)
            total_scanned += len(messages)
            total_upserted += self._index_store.upsert_messages(messages)
        payload = {
            "provider": self._provider_mode(provider),
            "enabled": bool(self.settings.apple.local_index_enabled),
            "days": days,
            "mailbox_count": len(mailboxes),
            "scanned_messages": total_scanned,
            "upserted_messages": total_upserted,
            "limit_per_mailbox": limit_per_mailbox,
            "timeout_seconds": (
                timeout_seconds
                if timeout_seconds is not None
                else self.settings.apple.index_rebuild_timeout_s
            ),
            "provider_attempts": provider_attempts,
            "fallback_activated": len(provider_attempts) > 1,
        }
        self._log(
            operation="rebuild_local_mail_index",
            provider=provider.provider_name,
            status="completed",
            started=started,
            inputs={
                "days": days,
                "account": account,
                "mailbox": mailbox,
                "limit_per_mailbox": limit_per_mailbox,
                "timeout_seconds": (
                    timeout_seconds
                    if timeout_seconds is not None
                    else self.settings.apple.index_rebuild_timeout_s
                ),
            },
            outputs=payload,
        )
        return payload

    def health_tool_result(self) -> ToolResult:
        started = time.perf_counter()
        health = self.health()
        return ToolResult(
            tool_name="apple_health",
            status="ok" if health.state == "ok" else "error",
            output=health.model_dump(mode="json"),
            error=None
            if health.state == "ok"
            else "; ".join(issue.message for issue in health.issues),
            telemetry={
                "latency_ms": int((time.perf_counter() - started) * 1000),
                "provider": health.provider,
            },
        )

    def _select_provider(self) -> AppleDataProvider:
        return self._candidate_providers()[0]

    def _candidate_providers(self) -> list[AppleDataProvider]:
        preferred = self.settings.apple.preferred_provider
        native = self._native_provider()
        mcp = self._mcp_provider()

        if not self.settings.apple.enabled:
            return [FallbackAppleProvider("Apple integration is disabled in config.")]

        if preferred == "mcp":
            primary, secondary = mcp, native
        else:
            primary, secondary = native, mcp

        primary_health = self._provider_health(primary)
        if (
            primary is not None
            and primary_health is not None
            and primary_health.state != "unavailable"
        ):
            ordered = [primary]
            if secondary is not None and secondary.provider_name != primary.provider_name:
                ordered.append(secondary)
            return ordered

        secondary_health = self._provider_health(secondary)
        if (
            secondary is not None
            and secondary_health is not None
            and secondary_health.state != "unavailable"
        ):
            return [secondary]

        return [FallbackAppleProvider(_fallback_message(primary_health, secondary_health))]

    def _run_provider_operation(
        self,
        operation: Callable[[AppleDataProvider], T],
        *,
        providers: list[AppleDataProvider] | None = None,
    ) -> tuple[AppleDataProvider, T, list[str]]:
        attempts: list[str] = []
        last_error: AppleProviderError | None = None
        for provider in providers or self._candidate_providers():
            attempts.append(provider.provider_name)
            try:
                return provider, operation(provider), attempts
            except AppleProviderError as exc:
                last_error = exc
                continue
        if last_error is not None:
            if len(attempts) > 1:
                raise AppleProviderError(
                    f"All Apple providers failed after fallback ({' -> '.join(attempts)}): {last_error}"  # noqa: E501
                ) from last_error
            raise last_error
        raise AppleProviderError("No Apple provider is currently available.")

    def _native_provider(self) -> AppleDataProvider:
        if self._native_provider_override is not None:
            return self._native_provider_override
        return NativeAppleDataProvider(
            preferred_mail_accounts=list(self.settings.apple.preferred_mail_account_names),
            preferred_calendar_names=list(self.settings.apple.preferred_calendar_names),
            body_preview_limit=self.settings.apple.body_preview_limit,
            script_timeout_s=self.settings.apple.native_timeout_s,
        )

    def _provider_for_rebuild(self, *, timeout_seconds: int | None = None) -> AppleDataProvider:
        base_provider = self._select_provider()
        if base_provider.provider_name != "native" or self._native_provider_override is not None:
            return base_provider
        timeout = timeout_seconds or self.settings.apple.index_rebuild_timeout_s
        return NativeAppleDataProvider(
            preferred_mail_accounts=list(self.settings.apple.preferred_mail_account_names),
            preferred_calendar_names=list(self.settings.apple.preferred_calendar_names),
            body_preview_limit=self.settings.apple.body_preview_limit,
            script_timeout_s=timeout,
        )

    def _mcp_provider(self) -> AppleDataProvider | None:
        if self._mcp_provider_override is not None:
            return self._mcp_provider_override
        server_name = str(self.settings.apple.mcp_server_name or "").strip()
        if not server_name:
            return None
        host = self._mcp_host
        if host is None:
            from brain.mcp.client import build_mcp_host

            host = build_mcp_host(
                self.settings,
                transport_factory=self._apple_mcp_transport_factory,
            )
        return MCPAppleDataProvider(host=host, server_name=server_name)

    def _apple_mcp_transport_factory(self, cfg):
        timeout_s = self.settings.apple.mcp_timeout_s
        if cfg.transport == "stdio":
            return StdioMCPTransport(cfg, timeout_s=timeout_s)
        return StreamableHTTPMCPTransport(cfg, timeout_s=timeout_s)

    @staticmethod
    def _provider_health(provider: AppleDataProvider | None) -> ProviderHealth | None:
        if provider is None:
            return None
        try:
            return provider.health()
        except Exception:
            return ProviderHealth(
                provider=provider.provider_name,  # type: ignore[arg-type]
                state="unavailable",
            )

    def _log(
        self,
        *,
        operation: str,
        provider: str,
        status: str,
        started: float,
        inputs: dict[str, Any],
        outputs: dict[str, Any],
    ) -> None:
        if self.event_log is None:
            return
        safe_inputs = dict(inputs)
        if "query" in safe_inputs and isinstance(safe_inputs["query"], str):
            safe_inputs["query"] = safe_inputs["query"][:120]
        self.event_log.log_event(
            event_type=f"apple.{operation}",
            actor="system",
            inputs=safe_inputs,
            outputs=outputs,
            status=status,
            latency_ms=int((time.perf_counter() - started) * 1000),
            metadata={"provider_selected": provider},
        )

    @staticmethod
    def _provider_mode(provider: AppleDataProvider):
        name = provider.provider_name
        if name == "mcp":
            return "mcp"
        if name == "fallback":
            return "fallback"
        return "native"

    def _configured_provider_mode(self):
        if (
            self.settings.apple.preferred_provider == "mcp"
            and str(self.settings.apple.mcp_server_name or "").strip()
        ):
            return "mcp"
        return "native"


def _attendee_emails(event: LocalCalendarEvent | None) -> list[str]:
    if event is None:
        return []
    emails = []
    for attendee in event.attendees:
        email = attendee.person.email
        if email:
            emails.append(email)
    return sorted(set(emails))


def _partition_day_events(
    events: list[LocalCalendarEvent],
) -> tuple[list[LocalCalendarEvent], list[LocalCalendarEvent], dict[str, str]]:
    actionable: list[LocalCalendarEvent] = []
    low_salience: list[LocalCalendarEvent] = []
    reasons: dict[str, str] = {}
    for event in events:
        reason = _low_salience_day_event_reason(event)
        if reason is None:
            actionable.append(event)
            continue
        low_salience.append(event)
        reasons[event.event_id or event.stable_ref or event.title] = reason
    return actionable, low_salience, reasons


def _low_salience_day_event_reason(event: LocalCalendarEvent) -> str | None:
    title = (event.title or "").strip().lower()
    if not title or not event.all_day:
        return None
    if "birthday" in title:
        return "birthday_all_day"
    if "anniversary" in title:
        return "anniversary_all_day"
    if "holiday" in title:
        return "holiday_all_day"
    return None


def _bundle_summary(event: LocalCalendarEvent | None, unread: list[LocalMailMessage]) -> str:
    if event is None:
        return "No upcoming meeting found."
    if not unread:
        return f"Next meeting: {event.title}. No unread attendee mail found."
    senders = sorted(
        {message.sender.email or message.sender.display_name or "unknown" for message in unread}
    )
    return (
        f"Next meeting: {event.title}. Found {len(unread)} unread message(s) from attendees: "
        + ", ".join(senders[:5])
    )


def _fallback_message(native_health: ProviderHealth, mcp_health: ProviderHealth | None) -> str:
    issues = [issue.message for issue in native_health.issues]
    if mcp_health is not None:
        issues.extend(issue.message for issue in mcp_health.issues)
    if not issues:
        return "No Apple provider is currently available."
    return " | ".join(dict.fromkeys(issues))
