"""Chat slash-command tests for meeting workflow."""

from __future__ import annotations

import sqlite3

from brain.cli import app
from brain.db.topology import StateDatabase

from .helpers import database_path, runner


def test_chat_meeting_flow_runs_workflow_steps(test_env) -> None:
    vault = test_env["vault"]
    transcript = vault / "meeting_chat.md"
    transcript.write_text(
        """
# Product Sync

Decisions:
- Decision: Keep launch scope to MVP because QA passed only core scenarios

Actions:
- Action: @alice to finalize release checklist due: 2026-02-14 priority: high
- Follow-up: @bob to prep customer note by 2026-02-15

Open Questions:
- Open question: Do we need legal sign-off for wave two?
""".strip(),
        encoding="utf-8",
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--permission-mode", "bypass"],
        input=(
            f'/meeting-flow {transcript} --meeting-title "Product Sync" '
            "--meeting-date 2026-02-10 --project alpha --engine local --yes\n"
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "Meeting Workflow Steps" in result.stdout
    assert "Extractor agent" in result.stdout
    assert "Verifier agent" in result.stdout
    assert "Planner agent" in result.stdout
    assert "Notifier agent" in result.stdout
    assert "Extracted:" in result.stdout

    with sqlite3.connect(database_path(StateDatabase.KNOWLEDGE)) as conn:
        decision_count = conn.execute("SELECT COUNT(*) FROM decision_catalog").fetchone()[0]
    with sqlite3.connect(database_path(StateDatabase.WORK)) as conn:
        task_count = conn.execute("SELECT COUNT(*) FROM scheduled_tasks").fetchone()[0]
    with sqlite3.connect(database_path(StateDatabase.RUNTIME)) as conn:
        runtime_count = conn.execute(
            "SELECT COUNT(*) FROM decision_records WHERE decision_key = 'myra.meeting.extract'"
        ).fetchone()[0]
        extractor_count = conn.execute(
            "SELECT COUNT(*) FROM decision_records WHERE decision_key = 'myra.meeting.extractor'"
        ).fetchone()[0]

    assert decision_count == 1
    assert task_count == 2
    assert runtime_count == 1
    assert extractor_count == 1


def test_chat_meeting_flow_review_mode_can_cancel_without_writes(test_env) -> None:
    vault = test_env["vault"]
    transcript = vault / "meeting_chat_review.md"
    transcript.write_text(
        """
# Product Sync

Decisions:
- Decision: Keep launch scope to MVP because QA passed only core scenarios

Actions:
- Action: @alice to finalize release checklist due: 2026-02-14 priority: high

Open Questions:
- Open question: Do we need legal sign-off for wave two?
""".strip(),
        encoding="utf-8",
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--permission-mode", "bypass"],
        input=(
            f'/meeting-flow review {transcript} --meeting-title "Product Sync" '
            "--meeting-date 2026-02-10 --project alpha --yes\n"
            "n\n"
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "Meeting Review Preview" in result.stdout
    assert "No write steps executed." in result.stdout

    with sqlite3.connect(database_path(StateDatabase.KNOWLEDGE)) as conn:
        decision_count = conn.execute("SELECT COUNT(*) FROM decision_catalog").fetchone()[0]
    with sqlite3.connect(database_path(StateDatabase.WORK)) as conn:
        task_count = conn.execute("SELECT COUNT(*) FROM scheduled_tasks").fetchone()[0]
    with sqlite3.connect(database_path(StateDatabase.RUNTIME)) as conn:
        runtime_count = conn.execute(
            "SELECT COUNT(*) FROM decision_records WHERE decision_key = 'myra.meeting.extract'"
        ).fetchone()[0]

    assert decision_count == 0
    assert task_count == 0
    assert runtime_count == 0


def test_chat_meeting_flow_rejects_invalid_engine(test_env) -> None:
    vault = test_env["vault"]
    transcript = vault / "meeting_chat_bad_engine.md"
    transcript.write_text("Decision: Keep launch scope to MVP", encoding="utf-8")

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--permission-mode", "bypass"],
        input=(f"/meeting-flow {transcript} --engine wrong --yes\n/exit\n"),
    )
    assert result.exit_code == 0
    assert "Invalid --engine" in result.stdout
