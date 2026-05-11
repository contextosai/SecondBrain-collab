"""Tests for sb meet CLI command."""

import json

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.config import reset_settings

pytestmark = [pytest.mark.integration]


runner = CliRunner()


@pytest.fixture(autouse=True)
def _reset_settings():
    """Reset the settings singleton before and after each test."""
    reset_settings()
    yield
    reset_settings()


@pytest.fixture
def cli_env(tmp_path, monkeypatch):
    """Set up isolated state + vault dirs."""
    monkeypatch.setenv("SB_CONFIG", str(tmp_path / "nonexistent_config.yaml"))
    monkeypatch.setenv("SB_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("SB_VAULT_DIR", str(tmp_path / "vault"))
    reset_settings()
    for d in ("00_inbox", "04_meetings", "03_decisions"):
        (tmp_path / "vault" / d).mkdir(parents=True, exist_ok=True)
    return tmp_path


class TestMeetCommand:
    def test_meet_with_text(self, cli_env):
        result = runner.invoke(
            app,
            [
                "meet",
                "--title",
                "Sprint Review",
                "--text",
                "Alice: Fix the bug. Bob: Agreed. Unique-M1.",
                "--json",
            ],
        )
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["status"] in ("indexed", "normalized")
        assert "04_meetings" in (data.get("vault_path") or "")

    def test_meet_emits_related_decision_and_task_notes(self, cli_env):
        result = runner.invoke(
            app,
            [
                "meet",
                "--title",
                "Architecture Sync",
                "--text",
                (
                    "Alice: We decided to use PostgreSQL for the new service. "
                    "Bob: Alice will prepare the migration plan by Friday."
                ),
                "--json",
            ],
        )
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["status"] in ("indexed", "normalized")
        assert any(path.startswith("03_decisions/") for path in data["related_vault_paths"])
        assert any(path.startswith("02_tasks/") for path in data["related_vault_paths"])

    def test_meet_with_file(self, cli_env):
        transcript = cli_env / "transcript.txt"
        transcript.write_text("Alice: Review the metrics.\nBob: Will prepare by Friday. Unique-M2.")

        result = runner.invoke(
            app,
            [
                "meet",
                "--title",
                "Weekly Sync",
                "--file",
                str(transcript),
                "--project",
                "secondbrain",
                "--json",
            ],
        )
        assert result.exit_code == 0, result.output

    def test_meet_with_people(self, cli_env):
        result = runner.invoke(
            app,
            [
                "meet",
                "--title",
                "Design Review",
                "--text",
                "Discussed the new API design. Unique-M3.",
                "--people",
                "Alice,Bob,Sanjay",
                "--json",
            ],
        )
        assert result.exit_code == 0, result.output

    def test_meet_missing_title(self, cli_env):
        result = runner.invoke(
            app,
            [
                "meet",
                "--text",
                "Some notes without title",
                "--json",
            ],
        )
        assert result.exit_code != 0

    def test_meet_no_input(self, cli_env):
        result = runner.invoke(
            app,
            [
                "meet",
                "--title",
                "Empty Meeting",
                "--json",
            ],
        )
        # Should fail gracefully (no stdin in test runner)
        assert result.exit_code != 0

    def test_meet_dedup(self, cli_env):
        args = [
            "meet",
            "--title",
            "Dedup Test",
            "--text",
            "Alice: Same content both times. Unique-M4.",
            "--json",
        ]
        result1 = runner.invoke(app, args)
        assert result1.exit_code == 0
        data1 = json.loads(result1.output)
        assert data1["status"] in ("indexed", "normalized")

        result2 = runner.invoke(app, args)
        assert result2.exit_code == 0
        data2 = json.loads(result2.output)
        assert data2["status"] == "duplicate"

    def test_meet_defer(self, cli_env):
        result = runner.invoke(
            app,
            [
                "meet",
                "--title",
                "Deferred Meeting",
                "--text",
                "Alice: Queue this meeting. Unique-M5.",
                "--defer",
                "--json",
            ],
        )
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["status"] == "persisted"
        assert data["deferred"] is True
