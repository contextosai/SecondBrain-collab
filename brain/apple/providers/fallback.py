"""Graceful diagnostic fallback provider."""

from __future__ import annotations

from datetime import datetime

from brain.apple.models import HealthIssue, ProviderHealth
from brain.apple.providers.base import AppleDataProvider, AppleSyncUnavailableError


class FallbackAppleProvider(AppleDataProvider):
    provider_name = "fallback"

    def __init__(self, issue_message: str) -> None:
        self._issue_message = issue_message

    def health(self) -> ProviderHealth:
        return ProviderHealth(
            provider="fallback",
            selected=True,
            state="unavailable",
            issues=[
                HealthIssue(
                    code="fallback_active",
                    severity="error",
                    message=self._issue_message,
                    remediation="Enable Apple integration on macOS or configure a local Apple MCP server.",  # noqa: E501
                )
            ],
        )

    def list_mailboxes(self, *, account: str | None = None):  # type: ignore[override]
        return []

    def search_mail(
        self,
        query: str,
        *,
        account: str | None = None,
        mailbox: str | None = None,
        unread_only: bool | None = None,
        sender: str | None = None,
        subject: str | None = None,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
        limit: int = 20,
    ):  # type: ignore[override]
        raise AppleSyncUnavailableError(self._issue_message)

    def get_message(self, identifier: str):  # type: ignore[override]
        raise AppleSyncUnavailableError(self._issue_message)

    def list_upcoming_events(
        self,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        calendar_names: list[str] | None = None,
        limit: int = 20,
    ):  # type: ignore[override]
        raise AppleSyncUnavailableError(self._issue_message)

    def get_next_meeting(self, *, now: datetime | None = None):  # type: ignore[override]
        raise AppleSyncUnavailableError(self._issue_message)

    def get_event(self, identifier: str):  # type: ignore[override]
        raise AppleSyncUnavailableError(self._issue_message)

    def get_event_attendees(self, identifier: str):  # type: ignore[override]
        raise AppleSyncUnavailableError(self._issue_message)

    def list_reminders(
        self,
        *,
        list_names: list[str] | None = None,
        include_completed: bool = False,
        due_before: datetime | None = None,
        limit: int = 20,
    ):  # type: ignore[override]
        raise AppleSyncUnavailableError(self._issue_message)

    def get_reminder(self, identifier: str):  # type: ignore[override]
        raise AppleSyncUnavailableError(self._issue_message)
