"""Focused chat session and resume integration tests."""

from __future__ import annotations

from sqlite3 import connect
from pathlib import Path

import pytest

from brain.chat.session_store import SessionStore, save_to_jsonl
from brain.cli import app
from brain.providers.base import ProviderResult, ToolCall

from .helpers import HistoryEchoProvider, ScriptedProvider, event_log, runner, runtime_db_path


pytestmark = pytest.mark.integration


def _assert_user_message(session_id: str, text: str) -> None:
    messages = event_log().get_chat_messages(session_id)
    assert any(msg["role"] == "user" and text in msg["content"] for msg in messages)


def test_chat_resumes_history_from_sqlite(monkeypatch, test_env):
    _ = test_env
    monkeypatch.setattr(
        "brain.cli.chat.make_provider",
        lambda provider_name, model: HistoryEchoProvider(),
    )

    first = runner.invoke(
        app,
        ["chat", "--provider", "openai", "--session", "resume_session_1"],
        input="first message\n/exit\n",
    )
    assert first.exit_code == 0
    assert "user_count=1" in first.stdout

    second = runner.invoke(
        app,
        ["chat", "--provider", "openai", "--session", "resume_session_1"],
        input="second message\n/exit\n",
    )
    assert second.exit_code == 0
    assert "user_count=2" in second.stdout


def test_chat_export_and_import_jsonl(monkeypatch, test_env):
    monkeypatch.setattr(
        "brain.cli.chat.make_provider",
        lambda provider_name, model: HistoryEchoProvider(),
    )

    seed = runner.invoke(
        app,
        ["chat", "--provider", "openai", "--session", "exportable_session"],
        input="hello export\n/exit\n",
    )
    assert seed.exit_code == 0

    export_path = Path(test_env["temp_dir"]) / "session_export.jsonl"
    exported = runner.invoke(
        app,
        ["chat", "--export", str(export_path), "--session", "exportable_session"],
    )
    assert exported.exit_code == 0
    assert export_path.exists()

    imported = runner.invoke(
        app,
        ["chat", "--import", str(export_path), "--session", "imported_session"],
    )
    assert imported.exit_code == 0

    imported_messages = event_log().get_chat_messages("imported_session")
    assert len(imported_messages) >= 2
    assert imported_messages[0]["role"] == "user"


def test_chat_import_replace_clears_stale_session_events(test_env):
    _ = test_env
    store = SessionStore(event_log())
    session_id = "replace_clears_events"
    store.create(session_id=session_id, provider="local", model="before", web_mode="off")
    store.append_event(session_id, "tool_result", {"tool_call_id": "old", "status": "ok"})
    assert store.list_events(session_id)

    import_path = Path(test_env["temp_dir"]) / "replace_session.jsonl"
    save_to_jsonl(
        messages=[
            {
                "role": "user",
                "content": "fresh import",
                "timestamp": "2026-05-06T00:00:00+00:00",
            }
        ],
        path=import_path,
        metadata={
            "session_id": session_id,
            "created_at": "2026-05-06T00:00:00+00:00",
            "updated_at": "2026-05-06T00:00:00+00:00",
            "provider": "local",
            "model": "after",
            "web_mode": "off",
        },
    )

    imported_id = store.import_jsonl(import_path, replace=True)

    assert imported_id == session_id
    assert store.list_events(session_id) == []
    imported = store.load(session_id)
    assert [message.content for message in imported.messages] == ["fresh import"]


def test_chat_session_slash_command_switches_active_session(test_env):
    _ = test_env
    session_a = "session_switch_a"
    session_b = "session_switch_b"

    seed_a = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", session_a],
        input="hello a\n/exit\n",
    )
    assert seed_a.exit_code == 0
    seed_b = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", session_b],
        input="hello b\n/exit\n",
    )
    assert seed_b.exit_code == 0

    switched = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", session_a],
        input=f"/session {session_b}\nmessage on b\n/exit\n",
    )
    assert switched.exit_code == 0
    assert f"Switched to session: {session_b}" in switched.stdout

    _assert_user_message(session_b, "message on b")
    messages_a = event_log().get_chat_messages(session_a)
    assert not any(msg["role"] == "user" and "message on b" in msg["content"] for msg in messages_a)


def test_chat_session_list_shows_recent_sessions_and_rename_hint(test_env):
    _ = test_env
    session_id = "session_preview_list"
    seeded = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", session_id],
        input="preview me please\n/exit\n",
    )
    assert seeded.exit_code == 0

    listed = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "session_preview_current"],
        input="/session list 5\n/exit\n",
    )
    assert listed.exit_code == 0
    assert "Recent Sessions" in listed.stdout
    assert session_id in listed.stdout
    assert "/rename <title>" in listed.stdout


def test_chat_session_slash_command_supports_rank_switch(test_env):
    _ = test_env
    session_a = "session_rank_a"
    session_b = "session_rank_b"

    seed_a = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", session_a],
        input="hello a\n/exit\n",
    )
    assert seed_a.exit_code == 0
    seed_b = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", session_b],
        input="hello b\n/exit\n",
    )
    assert seed_b.exit_code == 0

    switched = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", session_a],
        input="/session list 5\n/session #2\nmessage on ranked session\n/exit\n",
    )
    assert switched.exit_code == 0
    assert f"Switched to session: {session_b}" in switched.stdout

    _assert_user_message(session_b, "message on ranked session")
    messages_a = event_log().get_chat_messages(session_a)
    assert not any(
        msg["role"] == "user" and "message on ranked session" in msg["content"]
        for msg in messages_a
    )


def test_chat_session_rank_out_of_range_reports_error(test_env):
    _ = test_env
    session_id = "session_rank_bounds"
    seeded = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", session_id],
        input="hello\n/exit\n",
    )
    assert seeded.exit_code == 0

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", session_id],
        input="/session #9\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Session index out of range" in result.stdout


def test_chat_resume_flag_reuses_latest_session(test_env):
    _ = test_env
    older = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "resume_old"],
        input="old\n/exit\n",
    )
    assert older.exit_code == 0
    newer = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "resume_new"],
        input="new\n/exit\n",
    )
    assert newer.exit_code == 0

    resumed = runner.invoke(
        app,
        ["chat", "--provider", "local", "--resume"],
        input="/exit\n",
    )
    assert resumed.exit_code == 0
    assert "Resuming latest session: resume_new" in resumed.stdout
    assert "Session: resume_new" in resumed.stdout
    assert "Other recent chats available." in resumed.stdout
    assert "/session latest" in resumed.stdout
    assert "restart with sb chat --resume" not in resumed.stdout
    assert "(latest:" not in resumed.stdout


def test_chat_resume_rejects_session_override(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--resume", "--session", "manual_session"],
        input="/exit\n",
    )
    assert result.exit_code == 1
    assert "--resume/--resume-index cannot be used with --session" in result.stdout


def test_chat_resume_index_reuses_ranked_session(test_env):
    _ = test_env
    first = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "resume_rank_first"],
        input="first\n/exit\n",
    )
    assert first.exit_code == 0
    second = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "resume_rank_second"],
        input="second\n/exit\n",
    )
    assert second.exit_code == 0

    resumed = runner.invoke(
        app,
        ["chat", "--provider", "local", "--resume-index", "2"],
        input="/exit\n",
    )
    assert resumed.exit_code == 0
    assert "Resuming session #2: resume_rank_first" in resumed.stdout
    assert "Session: resume_rank_first" in resumed.stdout


def test_chat_resume_index_rejects_out_of_range(test_env):
    _ = test_env
    seeded = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "resume_rank_bounds"],
        input="seed\n/exit\n",
    )
    assert seeded.exit_code == 0

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--resume-index", "99"],
        input="/exit\n",
    )
    assert result.exit_code == 1
    assert "Requested --resume-index 99" in result.stdout


def test_chat_resume_index_rejects_resume_flag_combo(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--resume", "--resume-index", "1"],
        input="/exit\n",
    )
    assert result.exit_code == 1
    assert "--resume cannot be used with --resume-index" in result.stdout


def test_chat_rename_slash_command_persists_thread_title_across_metadata_updates(test_env):
    _ = test_env
    session_id = "rename_thread_1"
    title = "Quarterly planning"
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", session_id],
        input=f'/rename "{title}"\n/model local-v2\n/exit\n',
    )

    assert result.exit_code == 0
    assert f"Thread renamed: {title}" in result.stdout

    session = event_log().get_chat_session(session_id)
    assert session is not None
    assert session["title"] == title


def test_sessions_show_can_include_recent_tool_calls(monkeypatch, test_env):
    _ = test_env
    monkeypatch.setattr(
        "brain.cli.chat.make_provider",
        lambda provider_name, model: ScriptedProvider(
            [
                ProviderResult(tool_calls=[ToolCall(id="s1", name="open_loops", arguments={})]),
                ProviderResult(text="done"),
            ]
        ),
    )

    run = runner.invoke(
        app,
        ["chat", "--provider", "openai", "--web", "off", "--session", "session_tools_1"],
        input="show me loops\n/exit\n",
    )
    assert run.exit_code == 0

    shown = runner.invoke(
        app,
        ["sessions", "show", "session_tools_1", "--tool-calls", "--tool-calls-limit", "5"],
    )
    assert shown.exit_code == 0
    assert "Recent Tool Calls" in shown.stdout
    assert "session_tools_1:s1" in shown.stdout

    with connect(runtime_db_path()) as conn:
        tool_count = conn.execute(
            "SELECT COUNT(*) FROM tool_calls WHERE session_id='session_tools_1'"
        ).fetchone()[0]
    assert tool_count >= 1


def test_sessions_show_verbose_includes_persisted_diagnostics(test_env):
    _ = test_env
    log = event_log()
    session_store = SessionStore(log)
    session_id = "session_diagnostics_1"
    session_store.create(
        session_id=session_id,
        provider="openai",
        model="gpt-5-mini",
        web_mode="off",
        title="Diagnostics session",
    )
    log.log_chat_message(
        session_id=session_id,
        role="user",
        content="diagnose this",
    )
    session_store.append_event(
        session_id,
        "tool_outcome",
        {"tool_name": "write_file", "status": "ok", "tool_call_id": "write_1"},
    )
    session_store.append_event(
        session_id,
        "policy_decision",
        {
            "subject": "write_file",
            "outcome": "approved",
            "reason": "Operator approved this write.",
        },
    )
    session_store.append_event(
        session_id,
        "context_warning",
        {"level": "warning", "message": "Context window is getting full."},
    )
    session_store.append_event(
        session_id,
        "context_compacted",
        {"before_messages": 12, "after_messages": 6, "tokens_saved": 480},
    )
    session_store.append_event(
        session_id,
        "transport_diagnostic",
        {
            "provider_requested": "openai",
            "provider_actual": "openai",
            "status": "ready",
        },
    )
    session_store.append_event(
        session_id,
        "loop_warning",
        {
            "status": "blocked",
            "signal": "repeated_tool_signature",
            "reason": "same cycle",
            "repeat_count": 3,
            "max_repeats": 3,
        },
    )

    compact = runner.invoke(app, ["sessions", "show", session_id])
    assert compact.exit_code == 0
    assert "Diagnostics:" in compact.stdout
    assert "Run with --verbose for diagnostic details." in compact.stdout

    verbose = runner.invoke(app, ["sessions", "show", session_id, "--verbose"])
    assert verbose.exit_code == 0
    assert "Diagnostics" in verbose.stdout
    assert "tool_outcome" in verbose.stdout
    assert "policy_decision" in verbose.stdout
    assert "context_compacted" in verbose.stdout
    assert "transport_diagnostic" in verbose.stdout
    assert "loop_warning" in verbose.stdout
