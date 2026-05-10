"""Local Apple Mail/Calendar/Reminders integration for SecondBrain."""

from .models import (
    AppleEventListResult,
    AppleMailSearchResult,
    DayMailSummary,
    LocalAttendee,
    LocalCalendar,
    LocalCalendarEvent,
    LocalMailAccount,
    LocalMailMessage,
    LocalMailbox,
    LocalPerson,
    LocalReminder,
    LocalSyncStatus,
    MeetingMailBundle,
    ProviderHealth,
)
from .index_store import AppleMailIndexStore
from .service import AppleIntegrationService

__all__ = [
    "AppleEventListResult",
    "AppleIntegrationService",
    "AppleMailIndexStore",
    "AppleMailSearchResult",
    "DayMailSummary",
    "LocalAttendee",
    "LocalCalendar",
    "LocalCalendarEvent",
    "LocalMailAccount",
    "LocalMailMessage",
    "LocalMailbox",
    "LocalPerson",
    "LocalReminder",
    "LocalSyncStatus",
    "MeetingMailBundle",
    "ProviderHealth",
]
