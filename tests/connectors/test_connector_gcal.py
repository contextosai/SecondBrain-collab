"""Tests for brain.connectors.gcal.GCalConnector (all mocked)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock


def _raw_event(summary: str, start: str = "2026-04-06T09:00:00Z") -> dict:
    return {
        "id": "evt1",
        "summary": summary,
        "description": "",
        "start": {"dateTime": start},
        "end": {"dateTime": "2026-04-06T10:00:00Z"},
        "location": "Online",
        "attendees": [{"email": "a@b.com"}],
        "htmlLink": "https://calendar.google.com/event/evt1",
    }


def test_parse_event():
    from brain.connectors.gcal import _parse_event

    raw = _raw_event("Team Standup")
    event = _parse_event(raw, "primary")
    assert event.summary == "Team Standup"
    assert event.start == "2026-04-06T09:00:00Z"
    assert event.location == "Online"
    assert event.attendees == ["a@b.com"]
    assert event.calendar_id == "primary"


def test_parse_event_all_day():
    from brain.connectors.gcal import _parse_event

    raw = {
        "id": "e2",
        "summary": "Holiday",
        "description": "",
        "start": {"date": "2026-04-06"},
        "end": {"date": "2026-04-07"},
        "location": "",
        "attendees": [],
        "htmlLink": "",
    }
    event = _parse_event(raw, "primary")
    assert event.start == "2026-04-06"


def test_connector_from_settings():
    from brain.connectors.gcal import GCalConnector

    settings = MagicMock()
    settings.credentials_path = Path("/tmp/creds.json")
    settings.token_path = Path("/tmp/token.json")
    settings.scopes = ["https://www.googleapis.com/auth/calendar.readonly"]
    settings.calendar_ids = ["primary"]
    settings.days_ahead = 7

    connector = GCalConnector.from_settings(settings)
    assert connector._calendar_ids == ["primary"]
    assert connector._days_ahead == 7


def test_list_events_mocked(tmp_path):
    from brain.connectors.gcal import GCalConnector

    connector = GCalConnector(
        credentials_path=tmp_path / "creds.json",
        token_path=tmp_path / "token.json",
    )
    mock_svc = MagicMock()
    mock_svc.events().list().execute.return_value = {
        "items": [_raw_event("Standup"), _raw_event("Review")]
    }
    connector._service = mock_svc

    events = connector.list_events(days_ahead=1)
    assert len(events) == 2
    assert events[0].summary == "Standup"


def test_list_all_calendars_events_mocked(tmp_path):
    from brain.connectors.gcal import GCalConnector

    connector = GCalConnector(
        credentials_path=tmp_path / "creds.json",
        token_path=tmp_path / "token.json",
        calendar_ids=["primary", "work"],
    )
    mock_svc = MagicMock()
    mock_svc.events().list().execute.return_value = {"items": [_raw_event("Event")]}
    connector._service = mock_svc

    events = connector.list_all_calendars_events()
    # Two calendars × one event each = 2
    assert len(events) == 2


def test_list_calendars_mocked(tmp_path):
    from brain.connectors.gcal import GCalConnector

    connector = GCalConnector(
        credentials_path=tmp_path / "creds.json",
        token_path=tmp_path / "token.json",
    )
    mock_svc = MagicMock()
    mock_svc.calendarList().list().execute.return_value = {
        "items": [{"id": "primary", "summary": "My Calendar", "accessRole": "owner"}]
    }
    connector._service = mock_svc
    cals = connector.list_calendars()
    assert len(cals) == 1
    assert cals[0]["summary"] == "My Calendar"
