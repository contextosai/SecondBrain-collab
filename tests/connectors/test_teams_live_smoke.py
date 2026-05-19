"""Opt-in live Microsoft Teams Graph smoke tests.

These tests are skipped by default so normal CI and local validation remain offline-safe.
"""

from __future__ import annotations

import os

import pytest

from brain.connectors.teams import TeamsConnector


@pytest.mark.skipif(
    os.environ.get("SECOND_BRAIN_TEAMS_LIVE") != "1",
    reason="set SECOND_BRAIN_TEAMS_LIVE=1 to run live Microsoft Graph smoke tests",
)
def test_live_teams_profile_smoke() -> None:
    connector = TeamsConnector.from_env()
    assert connector.is_configured() is True
    payload = connector.get_profile()
    assert payload.get("status_code") == 200
    assert isinstance(payload.get("json"), dict)
