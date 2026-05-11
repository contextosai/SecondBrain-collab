from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_proactivity_review_json_emits_high_signal_loops(test_env):
    with (
        patch(
            "brain.cli.proactivity_cmd.build_ops_snapshot_payload",
            return_value={
                "operator_context": {
                    "stale_commitments": [
                        {"title": "Prepare checklist", "days_overdue": 8, "owner": "alice"}
                    ],
                    "dormant_projects": [{"name": "Alpha", "days_since_latest_meeting": 20}],
                    "decision_watchlist": [
                        {
                            "title": "Delay external alpha launch",
                            "assessment": "at_risk",
                            "stale_commitment_count": 1,
                            "pending_action_count": 0,
                            "denied_action_count": 1,
                        }
                    ],
                    "pending_governed_actions": [
                        {"action_type": "commitment_reminder", "title": "Send reminder"}
                    ],
                    "recent_denied_actions": [
                        {"action_type": "commitment_reminder", "title": "Denied reminder"}
                    ],
                },
                "recommended_actions": [
                    {
                        "why": "1 stale commitment(s) need attention",
                        "command": "sb commitments list --status open",
                    }
                ],
            },
        ),
        patch("brain.cli.proactivity_cmd._current_level", return_value="advisor"),
    ):
        result = runner.invoke(app, ["proactivity", "review", "--json"])

    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["proactivity_level"] == "advisor"
    assert payload["stale_commitments"][0]["title"] == "Prepare checklist"
    assert payload["dormant_projects"][0]["name"] == "Alpha"
    assert payload["decision_watchlist"][0]["title"] == "Delay external alpha launch"
    assert payload["recommended_actions"][0]["command"] == "sb commitments list --status open"


def test_proactivity_review_text_renders_sections(test_env):
    with (
        patch(
            "brain.cli.proactivity_cmd.build_ops_snapshot_payload",
            return_value={
                "operator_context": {
                    "stale_commitments": [
                        {"title": "Prepare checklist", "days_overdue": 8, "owner": "alice"}
                    ],
                    "dormant_projects": [{"name": "Alpha", "days_since_latest_meeting": 20}],
                    "decision_watchlist": [
                        {
                            "title": "Delay external alpha launch",
                            "assessment": "at_risk",
                            "stale_commitment_count": 1,
                            "pending_action_count": 0,
                            "denied_action_count": 1,
                        }
                    ],
                    "pending_governed_actions": [
                        {"action_type": "commitment_reminder", "title": "Send reminder"}
                    ],
                    "recent_denied_actions": [
                        {"action_type": "commitment_reminder", "title": "Denied reminder"}
                    ],
                },
                "recommended_actions": [
                    {
                        "why": "1 stale commitment(s) need attention",
                        "command": "sb commitments list --status open",
                    }
                ],
            },
        ),
        patch("brain.cli.proactivity_cmd._current_level", return_value="advisor"),
    ):
        result = runner.invoke(app, ["proactivity", "review"])

    assert result.exit_code == 0, result.stdout
    assert "Proactivity Review" in result.stdout
    assert "Stale Commitments" in result.stdout
    assert "Dormant Projects" in result.stdout
    assert "Decision Watchlist" in result.stdout
    assert "Pending Approvals" in result.stdout
    assert "Recent Denials" in result.stdout
    assert "Recommended Actions" in result.stdout
