"""CLI tests for OTA travel planning commands."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]

runner = CliRunner()

# Pin LLM understanding off for all plan tests so routing is deterministic
# (heuristic router only, no API calls). Without this, any xdist worker that
# inherited an API-key env var from another test can produce different intent
# classification and break approval-gating assertions.
_LLM_OFF = {"SB_TRAVEL_LLM_UNDERSTANDING": "off"}


def test_travel_plan_natural_language_ota_mode() -> None:
    result = runner.invoke(
        app,
        [
            "travel",
            "plan",
            "visa and insurance for thailand trip",
            "--json",
        ],
        env=_LLM_OFF,
    )
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["status"] in {"ok", "approval_required"}
    assert any(item["lob"] == "visa" for item in data["intents"])
    assert data["planner"]["engine"] == "combined"


def test_travel_plan_approval_required_for_booking() -> None:
    result = runner.invoke(
        app,
        [
            "travel",
            "plan",
            "book holiday package for goa",
            "--json",
        ],
        env=_LLM_OFF,
    )
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["approval_required"] is True


def test_travel_chat_exit() -> None:
    result = runner.invoke(app, ["travel", "chat"], input="exit\n")
    assert result.exit_code == 0
