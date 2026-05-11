from __future__ import annotations

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.cli._factory import _ensure_initialized
from brain.config import reset_settings
from brain.state import EventLog

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_home_first_run_shows_fixed_checklist(monkeypatch, temp_dir):
    config_path = temp_dir / "missing_config.yaml"
    vault_path = temp_dir / "vault"
    state_path = temp_dir / "state"

    monkeypatch.setenv("SB_CONFIG", str(config_path))
    monkeypatch.setenv("SB_VAULT_DIR", str(vault_path))
    monkeypatch.setenv("SB_STATE_DIR", str(state_path))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    reset_settings()
    try:
        result = runner.invoke(app, ["home"])
    finally:
        reset_settings()

    assert result.exit_code == 0
    assert "First-run checklist" in result.stdout
    assert "sb onboard" in result.stdout
    assert "sb doctor" in result.stdout
    assert "sb capture" in result.stdout
    assert "sb today" in result.stdout
    assert "sb inbox brief" in result.stdout
    assert "sb meeting prep" in result.stdout


def test_home_returning_state_shows_quick_actions(test_env):
    settings = _ensure_initialized()
    event_log = EventLog(settings.paths.db_path)
    event_log.log_chat_session(
        session_id="home_recent",
        provider="local",
        model="local-echo",
        web_mode="auto",
        title="Recent session",
    )

    result = runner.invoke(app, ["home"])

    assert result.exit_code == 0
    assert "Returning setup" in result.stdout
    assert "Recommended Now" in result.stdout
    assert "Operator Loops" in result.stdout
    assert "sb today" in result.stdout
    assert "sb capture note" in result.stdout
    assert "sb inbox brief" in result.stdout
    assert "sb meeting prep" in result.stdout
    assert "sb projects brief <project_id>" in result.stdout
    assert "sb proactivity review" in result.stdout
    assert "sb actions list --status pending_approval" in result.stdout
    assert "sb chat --resume" in result.stdout
    assert "Recent chats" in result.stdout


def test_home_operator_recommendations_derive_live_commands(test_env):
    from brain.cli import home as home_mod

    payload = {
        "recommended_actions": [
            {
                "why": "Next calendar event is coming up",
                "command": 'sb meeting prep "Customer Review"',
            },
            {"why": "2 unread Gmail message(s)", "command": "sb inbox brief"},
            {"why": "Highest-activity project: Alpha", "command": "sb projects brief proj_alpha"},
        ]
    }
    recommendations = home_mod._operator_recommendations(payload)

    commands = [command for _, command in recommendations]
    assert 'sb meeting prep "Customer Review"' in commands
    assert "sb inbox brief" in commands
    assert "sb projects brief proj_alpha" in commands


def test_home_renders_pending_approvals_from_snapshot(test_env):
    from brain.cli import home as home_mod

    payload = {
        "readiness": {
            "config_present": True,
            "config_path": "/tmp/config.yaml",
            "vault_exists": True,
            "vault_path": "/tmp/vault",
            "vault_doc_count": 12,
            "default_provider": {"status": "configured", "detail": "openai via OPENAI_API_KEY"},
            "promoted_knowledge_ready": True,
            "promoted_knowledge_count": 5,
            "context_index_ready": True,
            "context_item_count": 22,
            "recent_session_count": 1,
            "recent_session_ids": ["chat_1"],
            "first_run": False,
        },
        "operator_context": {
            "stale_commitments": [
                {
                    "commitment_id": "com_1",
                    "title": "Prepare checklist",
                    "days_overdue": 8,
                }
            ],
            "dormant_projects": [
                {
                    "project_id": "proj_alpha",
                    "name": "Alpha",
                    "days_since_latest_meeting": 20,
                }
            ],
            "decision_watchlist": [
                {
                    "decision_id": "dec_1",
                    "title": "Delay external alpha launch",
                    "assessment": "at_risk",
                    "stale_commitment_count": 1,
                    "pending_action_count": 1,
                    "denied_action_count": 0,
                }
            ],
            "pending_governed_actions": [
                {
                    "action_id": "act_1",
                    "action_type": "commitment_reminder",
                    "title": "Send reminder for commitment 'Prepare checklist'",
                    "target": "alice",
                    "commitment_id": "com_1",
                }
            ],
            "recent_denied_actions": [
                {
                    "action_id": "act_2",
                    "action_type": "commitment_reminder",
                    "title": "Send reminder for commitment 'Prepare checklist'",
                    "target": "alice",
                    "commitment_id": "com_1",
                }
            ],
        },
        "work_graph": {
            "top_items": [
                {
                    "entity_type": "approval",
                    "title": "Send reminder for commitment 'Prepare checklist'",
                    "why": "commitment reminder approval is waiting",
                    "score": 90,
                }
            ],
            "inbox_threads": [
                {
                    "subject": "Customer follow-up",
                    "from": "alice@example.com",
                    "waiting_state": "needs_reply",
                }
            ],
            "people_focus": [
                {
                    "display_name": "Alice",
                    "reason_summary": "unread inbox thread is waiting for a reply",
                    "score": 14,
                }
            ],
        },
        "recommended_actions": [
            {
                "why": "1 commitment reminder approval(s) waiting",
                "command": "sb actions list --status pending_approval --type commitment_reminder",
            }
        ],
    }

    table = home_mod._pending_approvals_table(payload)
    work_graph = home_mod._work_graph_focus_table(payload)
    inbox_threads = home_mod._inbox_threads_table(payload)
    people_focus = home_mod._people_focus_table(payload)
    denials = home_mod._recent_denials_table(payload)
    stale_loops = home_mod._stale_loops_table(payload)
    decision_watchlist = home_mod._decision_watchlist_table(payload)

    assert table is not None
    assert table.title == "Pending Approvals"
    assert work_graph is not None
    assert work_graph.title == "Work Graph Focus"
    assert inbox_threads is not None
    assert inbox_threads.title == "Inbox Reply Loops"
    assert people_focus is not None
    assert people_focus.title == "People Focus"
    assert denials is not None
    assert denials.title == "Recent Denials"
    assert stale_loops is not None
    assert stale_loops.title == "Stale Loops"
    assert decision_watchlist is not None
    assert decision_watchlist.title == "Decision Watchlist"


def test_home_rendering_includes_inbox_threads_and_people_focus(monkeypatch, test_env):
    from brain.cli import home as home_mod

    payload = {
        "readiness": {
            "config_present": True,
            "config_path": "/tmp/config.yaml",
            "vault_exists": True,
            "vault_path": "/tmp/vault",
            "vault_doc_count": 12,
            "default_provider": {"status": "configured", "detail": "openai via OPENAI_API_KEY"},
            "promoted_knowledge_ready": True,
            "promoted_knowledge_count": 5,
            "context_index_ready": True,
            "context_item_count": 22,
            "recent_session_count": 1,
            "recent_session_ids": ["chat_1"],
            "first_run": False,
        },
        "operator_context": {},
        "work_graph": {
            "top_items": [
                {
                    "entity_type": "inbox_thread",
                    "title": "Customer follow-up",
                    "why": "unread inbox thread is waiting for a reply",
                    "score": 66,
                }
            ],
            "inbox_threads": [
                {
                    "subject": "Customer follow-up",
                    "from": "alice@example.com",
                    "waiting_state": "needs_reply",
                }
            ],
            "people_focus": [
                {
                    "display_name": "Alice",
                    "reason_summary": "unread inbox thread is waiting for a reply",
                    "score": 14,
                }
            ],
        },
        "recommended_actions": [
            {
                "why": "Work Graph: unread inbox thread is waiting for a reply",
                "command": "sb drafts inbox-reply msg_1",
            }
        ],
    }

    monkeypatch.setattr(home_mod, "build_ops_snapshot_payload", lambda: payload)

    result = runner.invoke(app, ["home"])

    assert result.exit_code == 0
    assert "Inbox Reply Loops" in result.stdout
    assert "People Focus" in result.stdout
    assert "Customer follow-up" in result.stdout


def test_bare_sb_non_tty_keeps_banner_flow(monkeypatch, temp_dir):
    config_path = temp_dir / "missing_config.yaml"
    vault_path = temp_dir / "vault"
    state_path = temp_dir / "state"

    monkeypatch.setenv("SB_CONFIG", str(config_path))
    monkeypatch.setenv("SB_VAULT_DIR", str(vault_path))
    monkeypatch.setenv("SB_STATE_DIR", str(state_path))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    reset_settings()
    try:
        result = runner.invoke(app, [])
    finally:
        reset_settings()

    assert result.exit_code == 0
    assert "Welcome" in result.stdout
    assert "sb onboard" in result.stdout
    assert "sb home" in result.stdout
    assert "sb capture note" in result.stdout
    assert "sb today" in result.stdout
    assert "sb inbox brief" in result.stdout
    assert "sb meeting prep" in result.stdout


def test_sb_help_surfaces_operator_loop():
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "Personal operating system for trusted memory and action" in result.stdout
    assert "sb home" in result.stdout
    assert 'sb capture note "Remember this"' in result.stdout
    assert "sb today" in result.stdout
    assert "sb inbox brief" in result.stdout
    assert "sb meeting prep" in result.stdout


def test_doctor_fix_creates_safe_local_scaffolding(monkeypatch, temp_dir):
    config_path = temp_dir / "missing_config.yaml"
    vault_path = temp_dir / "vault"
    state_path = temp_dir / "state"

    monkeypatch.setenv("SB_CONFIG", str(config_path))
    monkeypatch.setenv("SB_VAULT_DIR", str(vault_path))
    monkeypatch.setenv("SB_STATE_DIR", str(state_path))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    reset_settings()
    try:
        first = runner.invoke(app, ["doctor", "--fix"])
        second = runner.invoke(app, ["doctor", "--fix"])
    finally:
        reset_settings()

    assert first.exit_code == 0
    assert config_path.exists()
    assert vault_path.exists()
    assert state_path.exists()
    assert (vault_path / "00_inbox").exists()
    assert (vault_path / "03_decisions").exists()
    assert (vault_path / "04_meetings").exists()
    assert "Created starter config" in first.stdout
    assert "Ensured state dir" in first.stdout
    assert "manual action" in first.stdout.lower()
    assert "LLM provider not configured" in first.stdout or "LLM provider not ready" in first.stdout

    assert second.exit_code == 0
    assert "already present" in second.stdout
