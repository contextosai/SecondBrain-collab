from __future__ import annotations

from brain.cli import app

from .helpers import event_log, runner


def test_chat_startup_header_and_context_hint(test_env):
    result = runner.invoke(
        app, ["chat", "--provider", "local", "--session", "ux_header"], input="/exit\n"
    )

    assert result.exit_code == 0
    assert "Session: ux_header" in result.stdout
    assert "Profile: default" in result.stdout
    assert "Provider: local" in result.stdout
    assert "Permission:" in result.stdout
    assert "Web:" in result.stdout
    assert "Use `sb capture ...` for quick context" in result.stdout
    assert "sb ingest vault/" in result.stdout


def test_chat_help_is_curated_by_default(test_env):
    result = runner.invoke(app, ["chat", "--provider", "local"], input="/help\n/exit\n")

    assert result.exit_code == 0
    assert "Chat Basics" in result.stdout
    assert "/help all for the full list" in result.stdout
    assert "Available Commands" not in result.stdout


def test_chat_help_all_shows_full_registry(test_env):
    result = runner.invoke(app, ["chat", "--provider", "local"], input="/help all\n/exit\n")

    assert result.exit_code == 0
    assert "Available Commands" in result.stdout
    assert "/ingest <path>" in result.stdout
    assert "/rename <title>" in result.stdout


def test_chat_shows_single_resume_hint_when_recent_sessions_exist(test_env):
    event_log().log_chat_session(
        session_id="older_session",
        provider="local",
        model="local-echo",
        web_mode="auto",
        title="Older",
    )

    result = runner.invoke(
        app, ["chat", "--provider", "local", "--session", "new_session"], input="/exit\n"
    )

    assert result.exit_code == 0
    assert "Recent chats available." in result.stdout
    assert "chat --resume" in result.stdout


def test_chat_existing_session_shows_other_recent_chats_hint(test_env):
    seeded_other = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "other_recent_hint"],
        input="other\n/exit\n",
    )
    assert seeded_other.exit_code == 0

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "existing_hint_seed"],
        input="hello\n/exit\n",
    )
    assert result.exit_code == 0

    follow_up = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "existing_hint_seed"],
        input="/exit\n",
    )

    assert follow_up.exit_code == 0
    assert "Other recent chats available." in follow_up.stdout
    assert "/session latest" in follow_up.stdout
    assert "chat --resume" not in follow_up.stdout
    assert "(latest:" not in follow_up.stdout


def test_chat_antahkarana_header_and_status_command_defaults_on(test_env):
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "vedic_chat_1"],
        input="/antahkarana status\n/exit\n",
    )

    assert result.exit_code == 0
    assert "Antahkarana runtime: on" in result.stdout
    assert "No Antahkarana runtime turn has run yet in this session." in result.stdout


def test_chat_can_disable_antahkarana_per_session(test_env):
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--no-antahkarana", "--session", "vedic_chat_off_1"],
        input="/antahkarana status\n/exit\n",
    )

    assert result.exit_code == 0
    assert "Antahkarana runtime: off" in result.stdout
