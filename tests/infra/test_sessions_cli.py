"""CLI tests for chat session inspection commands."""

from __future__ import annotations
import pytest

import json

from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _load_json(stdout: str) -> dict:
    return json.loads(stdout.strip())


def test_sessions_list_and_show_json(test_env):
    _ = test_env
    session_id = "sessions_cli_demo_1"

    seeded = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", session_id, "--web", "off"],
        input="hello\n/exit\n",
    )
    assert seeded.exit_code == 0

    listed = runner.invoke(app, ["sessions", "list", "--json"])
    assert listed.exit_code == 0
    payload = _load_json(listed.stdout)
    assert payload["count"] >= 1
    session_ids = {s.get("session_id") for s in payload["sessions"]}
    assert session_id in session_ids
    target_row = next(s for s in payload["sessions"] if s.get("session_id") == session_id)
    assert isinstance(target_row.get("rank"), int)
    assert int(target_row["rank"]) >= 1
    assert "last_role" in target_row
    assert "last_message_preview" in target_row
    assert isinstance(target_row["last_message_preview"], str)
    assert target_row["last_message_preview"].strip()

    shown = runner.invoke(app, ["sessions", "show", session_id, "--json"])
    assert shown.exit_code == 0
    details = _load_json(shown.stdout)
    assert details["session"]["session_id"] == session_id
    assert details["message_count"] >= 2
    assert isinstance(details["messages"], list)


def test_sessions_show_missing_session_returns_error(test_env):
    _ = test_env
    missing = runner.invoke(app, ["sessions", "show", "does_not_exist"])
    assert missing.exit_code == 1
    assert "Session not found" in missing.stdout


def test_chat_import_sets_session_message_count_for_sessions_list(test_env, tmp_path):
    _ = test_env
    source_session = "sessions_import_src"
    imported_session = "sessions_import_dst"
    export_path = tmp_path / "sessions_import.jsonl"

    seeded = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", source_session, "--web", "off"],
        input="hello\n/exit\n",
    )
    assert seeded.exit_code == 0

    exported = runner.invoke(
        app,
        ["chat", "--export", str(export_path), "--session", source_session],
    )
    assert exported.exit_code == 0

    imported = runner.invoke(
        app,
        ["chat", "--import", str(export_path), "--session", imported_session],
    )
    assert imported.exit_code == 0

    listed = runner.invoke(app, ["sessions", "list", "--json"])
    assert listed.exit_code == 0
    payload = _load_json(listed.stdout)
    imported_row = next(s for s in payload["sessions"] if s.get("session_id") == imported_session)
    assert imported_row["message_count"] >= 2
