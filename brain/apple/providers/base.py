"""Provider interfaces and shared errors for local Apple data access."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

from brain.apple.models import (
    LocalCalendarEvent,
    LocalMailbox,
    LocalMailMessage,
    LocalReminder,
    ProviderHealth,
)


class AppleProviderError(RuntimeError):
    """Base error for Apple provider operations."""


class ApplePermissionError(AppleProviderError):
    """Raised when macOS automation/privacy permissions block access."""


class AppleSyncUnavailableError(AppleProviderError):
    """Raised when local mail/calendar sync state is not ready."""


class MailProvider(ABC):
    @abstractmethod
    def list_mailboxes(self, *, account: str | None = None) -> list[LocalMailbox]:
        raise NotImplementedError

    @abstractmethod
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
        raise NotImplementedError

    @abstractmethod
    def get_message(self, identifier: str) -> LocalMailMessage | None:
        raise NotImplementedError


class CalendarProvider(ABC):
    @abstractmethod
    def list_upcoming_events(
        self,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        calendar_names: list[str] | None = None,
        limit: int = 20,
    ) -> list[LocalCalendarEvent]:
        raise NotImplementedError

    @abstractmethod
    def get_next_meeting(self, *, now: datetime | None = None) -> LocalCalendarEvent | None:
        raise NotImplementedError

    @abstractmethod
    def get_event(self, identifier: str) -> LocalCalendarEvent | None:
        raise NotImplementedError

    @abstractmethod
    def get_event_attendees(self, identifier: str) -> list[str]:
        raise NotImplementedError


class AppleDataProvider(MailProvider, CalendarProvider, ABC):
    provider_name: str

    @abstractmethod
    def health(self) -> ProviderHealth:
        raise NotImplementedError

    def list_reminders(
        self,
        *,
        list_names: list[str] | None = None,
        include_completed: bool = False,
        due_before: datetime | None = None,
        limit: int = 20,
    ) -> list[LocalReminder]:
        raise AppleProviderError("Reminder support is not available for this provider.")

    def get_reminder(self, identifier: str) -> LocalReminder | None:
        raise AppleProviderError("Reminder support is not available for this provider.")
