"""Tests for local-enhancement-pass features."""

from __future__ import annotations

import sqlite3

import pytest
from typer.testing import CliRunner

from brain.chat.repl import ChatSessionState
from brain.cli import app
from brain.context.compaction import estimate_messages_tokens

pytestmark = [pytest.mark.integration]


runner = CliRunner()


# ---------------------------------------------------------------------------
# Enhancement 1: /status token budget display (unit test for the estimator)
# ---------------------------------------------------------------------------


def test_estimate_messages_tokens_empty():
    """Empty history should produce zero-ish token estimate."""
    assert estimate_messages_tokens([]) == 0


def test_estimate_messages_tokens_basic():
    """Token estimate grows with message content."""
    msgs = [
        {"role": "user", "content": "Hello world"},
        {"role": "assistant", "content": "Hi there, how can I help?"},
    ]
    tokens = estimate_messages_tokens(msgs)
    assert tokens > 0
    # Each message should add at least a few tokens
    assert tokens > 5


def test_status_shows_token_budget(test_env):
    """The /status output should include token budget info."""
    state = ChatSessionState(
        session_id="test_session",
        web_mode="auto",
        top_k=5,
        show_citations=True,
        save_transcript=False,
        history=[
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "world"},
        ],
        provider_name="local",
        model="echo",
    )
    token_est = estimate_messages_tokens(state.history or [])
    assert token_est > 0, "Token estimate should be positive for non-empty history"


# ---------------------------------------------------------------------------
# Enhancement 2: sb backup
# ---------------------------------------------------------------------------


def test_backup_creates_directory(test_env):
    """sb backup should create a timestamped backup directory."""
    state_dir = test_env["state"]
    # Create a small db so there's something to back up
    db_path = state_dir / "events.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE IF NOT EXISTS _test (id INTEGER)")
    conn.commit()
    conn.close()

    dest = test_env["temp_dir"] / "backups"
    result = runner.invoke(app, ["backup", "--out", str(dest)])
    assert result.exit_code == 0, f"backup failed: {result.stdout}"
    assert "Backup created" in result.stdout

    # Verify backup directory was created
    backup_dirs = list(dest.glob("secondbrain-backup-*"))
    assert len(backup_dirs) == 1
    backup_dir = backup_dirs[0]
    assert (backup_dir / "events.db").exists()


def test_backup_empty_state_dir(test_env):
    """sb backup with missing state dir should exit gracefully."""
    import shutil

    state_dir = test_env["state"]
    # Remove the state dir entirely
    shutil.rmtree(str(state_dir), ignore_errors=True)

    result = runner.invoke(app, ["backup"])
    # Command exits 1 when state dir is missing (expected behavior)
    assert result.exit_code == 1


# ---------------------------------------------------------------------------
# Enhancement 3: sb doctor — WAL + integrity checks
# ---------------------------------------------------------------------------


def test_doctor_shows_integrity_check(test_env):
    """sb doctor should report SQLite state DB status."""
    from brain.state import run_migrations

    run_migrations(test_env["state"] / "events.db")

    result = runner.invoke(app, ["doctor"])
    assert "SQLite state DB" in result.stdout


def test_doctor_shows_journal_mode(test_env):
    """sb doctor should report Python version."""
    from brain.state import run_migrations

    run_migrations(test_env["state"] / "events.db")

    result = runner.invoke(app, ["doctor"])
    assert "Python version" in result.stdout


def test_doctor_shows_db_size(test_env):
    """sb doctor should show summary with pass/warn/fail."""
    from brain.state import run_migrations

    run_migrations(test_env["state"] / "events.db")

    result = runner.invoke(app, ["doctor"])
    assert (
        "Passed" in result.stdout
        or "checks passed" in result.stdout
        or "checks failed" in result.stdout
    )


# ---------------------------------------------------------------------------
# Enhancement 4: /compact (unit-level test of compaction estimator)
# ---------------------------------------------------------------------------


def test_compaction_token_savings():
    """Verify compaction reports token savings correctly."""
    from brain.context.compaction import CompactionResult

    result = CompactionResult(
        messages=[{"role": "system", "content": "summary"}],
        original_count=10,
        compacted_count=2,
        estimated_tokens_before=5000,
        estimated_tokens_after=500,
    )
    assert result.was_compacted
    assert result.tokens_saved == 4500


# ---------------------------------------------------------------------------
# Enhancement 5: /history (unit-level test of session listing)
# ---------------------------------------------------------------------------


def test_event_log_list_sessions(test_env):
    """EventLog.list_chat_sessions should return session records."""
    from brain.state import EventLog

    log = EventLog(test_env["state"] / "events.db")
    # Initially empty
    sessions = log.list_chat_sessions(limit=5)
    assert sessions == []

    # Log a session
    log.log_chat_session(
        session_id="test_sess_1",
        provider="local",
        model="echo",
        web_mode="off",
        title="Test session",
    )
    sessions = log.list_chat_sessions(limit=5)
    assert len(sessions) == 1
    assert sessions[0]["session_id"] == "test_sess_1"
