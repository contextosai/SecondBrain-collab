"""Google Calendar connector — read upcoming events via Google OAuth2.

Usage::

    connector = GCalConnector.from_settings(settings.connectors.gcal)
    events = connector.list_events(days_ahead=7)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from brain.connectors.google_auth import ensure_credentials

logger = logging.getLogger(__name__)

_MISSING_SDK = (
    "Google connector requires google-auth libraries.\n"
    "Install with:  pip install google-auth google-auth-oauthlib google-api-python-client"
)

_DEFAULT_SCOPES = ["https://www.googleapis.com/auth/calendar.readonly"]

try:
    from googleapiclient.discovery import build as _build_service

    _API_AVAILABLE = True
except ImportError:
    _API_AVAILABLE = False


@dataclass
class CalendarEvent:
    """Simplified Google Calendar event."""

    id: str
    summary: str
    description: str
    start: str
    end: str
    location: str
    attendees: list[str]
    calendar_id: str
    html_link: str


class GCalConnector:
    """Read Google Calendar events via the Google Calendar API."""

    def __init__(
        self,
        credentials_path: Path,
        token_path: Path,
        scopes: list[str] | None = None,
        calendar_ids: list[str] | None = None,
        days_ahead: int = 7,
    ) -> None:
        self._credentials_path = Path(credentials_path)
        self._token_path = Path(token_path)
        self._scopes = scopes or _DEFAULT_SCOPES
        self._calendar_ids = calendar_ids or ["primary"]
        self._days_ahead = days_ahead
        self._service: Any = None

    @classmethod
    def from_settings(cls, settings: Any) -> "GCalConnector":
        return cls(
            credentials_path=settings.credentials_path,
            token_path=settings.token_path,
            scopes=list(settings.scopes),
            calendar_ids=list(settings.calendar_ids),
            days_ahead=settings.days_ahead,
        )

    def _ensure_service(self) -> Any:
        if self._service is not None:
            return self._service
        if not _API_AVAILABLE:
            raise ImportError(_MISSING_SDK)
        creds = ensure_credentials(self._credentials_path, self._token_path, self._scopes)
        self._service = _build_service("calendar", "v3", credentials=creds)
        return self._service

    def authenticate(self, no_browser: bool = False) -> None:
        """Run the OAuth2 flow explicitly."""
        if not _API_AVAILABLE:
            raise ImportError(_MISSING_SDK)
        ensure_credentials(
            self._credentials_path,
            self._token_path,
            self._scopes,
            no_browser=no_browser,
        )
        self._service = None

    def list_events(
        self,
        days_ahead: int | None = None,
        calendar_id: str = "primary",
        max_results: int = 50,
    ) -> list[CalendarEvent]:
        """Return upcoming events from the specified calendar."""
        svc = self._ensure_service()
        ahead = days_ahead if days_ahead is not None else self._days_ahead

        now = datetime.now(timezone.utc)
        time_min = now.isoformat()
        time_max = (now + timedelta(days=ahead)).isoformat()

        result = (
            svc.events()
            .list(
                calendarId=calendar_id,
                timeMin=time_min,
                timeMax=time_max,
                maxResults=max_results,
                singleEvents=True,
                orderBy="startTime",
            )
            .execute()
        )

        events = []
        for item in result.get("items", []):
            events.append(_parse_event(item, calendar_id))
        return events

    def list_all_calendars_events(
        self,
        days_ahead: int | None = None,
        max_results_per_calendar: int = 50,
    ) -> list[CalendarEvent]:
        """Return events from all configured calendar IDs."""
        events = []
        for cal_id in self._calendar_ids:
            try:
                events.extend(
                    self.list_events(
                        days_ahead=days_ahead,
                        calendar_id=cal_id,
                        max_results=max_results_per_calendar,
                    )
                )
            except Exception as exc:
                logger.warning("Failed to fetch calendar %s: %s", cal_id, exc)
        # Sort by start time
        events.sort(key=lambda e: e.start)
        return events

    def list_calendars(self) -> list[dict[str, Any]]:
        """Return the list of calendars the user has access to."""
        svc = self._ensure_service()
        result = svc.calendarList().list().execute()
        return result.get("items", [])


def _parse_event(raw: dict[str, Any], calendar_id: str) -> CalendarEvent:
    start = raw.get("start", {})
    end = raw.get("end", {})
    attendees = [a.get("email", "") for a in raw.get("attendees", []) if a.get("email")]
    return CalendarEvent(
        id=raw.get("id", ""),
        summary=raw.get("summary", "(no title)"),
        description=raw.get("description", ""),
        start=start.get("dateTime", start.get("date", "")),
        end=end.get("dateTime", end.get("date", "")),
        location=raw.get("location", ""),
        attendees=attendees,
        calendar_id=calendar_id,
        html_link=raw.get("htmlLink", ""),
    )
