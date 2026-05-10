from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings, reset_settings
from brain.ingest.capture_store import CaptureStore
from brain.ingest.models import RawCapture, SourceType
from brain.state import run_migrations

pytestmark = [pytest.mark.integration]


runner = CliRunner()


@pytest.fixture(autouse=True)
def _reset_settings_fixture():
    reset_settings()
    yield
    reset_settings()


@pytest.fixture
def cli_env(tmp_path, monkeypatch):
    state_dir = tmp_path / "state"
    vault_dir = tmp_path / "vault"
    monkeypatch.setenv("SB_CONFIG", str(tmp_path / "missing-config.yaml"))
    monkeypatch.setenv("SB_STATE_DIR", str(state_dir))
    monkeypatch.setenv("SB_VAULT_DIR", str(vault_dir))
    settings = get_settings()
    state_dir.mkdir(parents=True, exist_ok=True)
    for subdir in ("00_inbox", "02_tasks", "03_decisions", "04_meetings"):
        (vault_dir / subdir).mkdir(parents=True, exist_ok=True)
    run_migrations(settings.paths.db_path)
    return settings


def test_indriya_sources_lists_builtin_profiles(cli_env):
    _ = cli_env
    result = runner.invoke(app, ["indriya", "sources", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    profile_ids = {row["profile_id"] for row in payload["sources"]}
    assert "files" in profile_ids
    assert "browser_clip_localhost" in profile_ids


def test_indriya_enable_and_disable_source(cli_env):
    _ = cli_env
    enabled = runner.invoke(app, ["indriya", "enable", "browser_clip_localhost", "--json"])
    assert enabled.exit_code == 0, enabled.output
    enabled_payload = json.loads(enabled.output)
    assert enabled_payload["enabled"] is True

    disabled = runner.invoke(app, ["indriya", "disable", "browser_clip_localhost", "--json"])
    assert disabled.exit_code == 0, disabled.output
    disabled_payload = json.loads(disabled.output)
    assert disabled_payload["enabled"] is False


def test_indriya_recent_command_reports_recent_captures(cli_env):
    store = CaptureStore(cli_env.paths.db_path)
    store.save(
        RawCapture(
            source_type=SourceType.BROWSER_CLIP,
            title_hint="Recent clip",
            raw_text="# Browser Clip\nImportant recent context",
            project_hint="indriya",
        )
    )
    result = runner.invoke(app, ["indriya", "recent", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["capture_count"] == 1
    assert payload["items"][0]["source_type"] == "browser_clip"


def test_indriya_insights_command_builds_summary(cli_env):
    store = CaptureStore(cli_env.paths.db_path)
    store.save(
        RawCapture(
            source_type=SourceType.APPLE_REMINDER,
            title_hint="Pay invoice",
            raw_text="# Reminder\nPay invoice this week",
            tags=["task"],
        )
    )
    result = runner.invoke(app, ["indriya", "insights", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert "recent capture(s)" in payload["summary"]
    assert payload["urgent_items"][0]["source_type"] == "apple_reminder"


def test_indriya_recent_command_renders_local_time(cli_env):
    cli_env.time.timezone = "Asia/Kolkata"
    store = CaptureStore(cli_env.paths.db_path)
    store.save(
        RawCapture(
            source_type=SourceType.BROWSER_CLIP,
            title_hint="Recent clip",
            raw_text="# Browser Clip\nImportant recent context",
            project_hint="indriya",
            captured_at=datetime(2026, 3, 8, 10, 0, tzinfo=UTC),
        )
    )
    result = runner.invoke(app, ["indriya", "recent", "--hours", "10000"])
    assert result.exit_code == 0, result.output
    assert "2026-03-08 03:30 PM IST" in result.output
