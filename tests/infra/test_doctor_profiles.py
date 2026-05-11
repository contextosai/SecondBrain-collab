"""Doctor checks for profile tool-set validation."""

from __future__ import annotations

import os

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.config import reset_settings

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_doctor_fails_for_unknown_profile_tool_set(test_env, monkeypatch, tmp_path):
    _ = test_env
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
agents:
  default_profile: default
  profiles:
    default:
      description: "Test profile"
      think_level: "off"
      web_mode: "off"
      top_k: 3
      max_steps: 4
      timeout_s: 30
      lane: "default"
      tool_sets: ["code", "invalid_set"]
""".strip()
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("SB_CONFIG", str(config_path))
    reset_settings()
    try:
        result = runner.invoke(app, ["doctor"])
    finally:
        reset_settings()

    assert result.exit_code == 1
    assert "unknown tool set" in result.stdout.lower()


def test_doctor_reports_sqlite_health_and_summary(test_env):
    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0
    assert "SQLite journal mode" in result.stdout
    assert "SQLite integrity" in result.stdout
    assert "Summary:" in result.stdout


def test_doctor_ready_state_suggests_resume_or_ask(test_env):
    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0
    assert "sb today" in result.stdout
    assert "sb inbox brief" in result.stdout or "sb chat" in result.stdout


def test_doctor_uses_shared_provider_status(test_env, monkeypatch):
    _ = test_env
    monkeypatch.setattr(
        "brain.cli.doctor.default_synthesis_provider_status",
        lambda _settings=None: ("openai", False, "openai selected but OPENAI_API_KEY is not set"),
    )

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0
    assert "LLM provider not ready" in result.stdout
    assert "OPENAI_API_KEY" in result.stdout


def test_doctor_suggests_repo_local_state_when_configured_state_is_unwritable(
    test_env, monkeypatch
):
    state_dir = test_env["state"]
    repo_config = test_env["temp_dir"] / ".secondbrain" / "config" / "config.yaml"
    repo_config.parent.mkdir(parents=True)
    repo_config.write_text("paths: {}\n", encoding="utf-8")
    monkeypatch.chdir(test_env["temp_dir"])

    real_access = os.access

    def fake_access(path, mode):
        if path == state_dir:
            return False
        return real_access(path, mode)

    monkeypatch.setattr("brain.cli.doctor.os.access", fake_access)

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 1
    assert "State dir is not writable" in result.stdout
    assert "Embedding model skipped" in result.stdout
    assert "SQLite state DB" in result.stdout
    assert "Skipped until the state dir is writable" in result.stdout
    assert "For this checkout:" in result.stdout
    assert "SB_STATE_DIR=" in result.stdout
