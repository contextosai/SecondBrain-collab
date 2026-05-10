"""Tests for meeting-to-decisions extraction flow."""

from __future__ import annotations
import pytest

import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import patch

from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.connectors.gcal import CalendarEvent
from brain.connectors.gmail import GmailMessage
from brain.decisions.meeting import MeetingNotesExtractor
from brain.projects.store import ProjectStore
from brain.db.topology import StateDatabase, db_path_for

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_meeting_notes_extractor_parses_structured_sections() -> None:
    source = """
# Weekly Product Sync

Decisions:
- Decision: Keep the pilot cohort to five accounts because onboarding load is high

Action Items:
- @alice to finalize pilot scope due: 2026-02-15 priority: high
- Follow-up: @bob to draft rollout email by 2026-02-20

Open Questions:
- Open question: Do we need legal review before launch?
"""
    parsed = MeetingNotesExtractor().extract(source)

    assert len(parsed.decisions) == 1
    assert parsed.decisions[0].text == "Keep the pilot cohort to five accounts"
    assert parsed.decisions[0].rationale == "onboarding load is high"

    assert len(parsed.actions) == 2
    assert parsed.actions[0].owner == "alice"
    assert parsed.actions[0].due_date == "2026-02-15"
    assert parsed.actions[0].priority == "high"
    assert parsed.actions[1].owner == "bob"
    assert parsed.actions[1].due_date == "2026-02-20"

    assert len(parsed.questions) == 1
    assert parsed.questions[0].text == "Do we need legal review before launch?"


def test_decisions_meeting_command_extracts_and_persists(test_env) -> None:
    vault = test_env["vault"]
    transcript = vault / "team_sync.md"
    transcript.write_text(
        """
# Team Sync

Decisions:
- Decision: Launch pilot in March because QA findings are resolved

Actions:
- Action: @alice to finalize pilot checklist due: 2026-02-21 priority: high
- Follow-up: @bob to write launch email by 2026-02-25

Questions:
- Open question: Which customers should be in wave two?
""".strip(),
        encoding="utf-8",
    )

    result = runner.invoke(
        app,
        [
            "decisions",
            "meeting",
            str(transcript),
            "--meeting-title",
            "Team Sync",
            "--meeting-date",
            "2026-02-10",
            "--project",
            "alpha",
            "--engine",
            "local",  # pin to local pipeline for deterministic task count
        ],
    )
    assert result.exit_code == 0
    assert "Extracted:" in result.stdout
    assert "Decision artifact:" in result.stdout
    assert "Follow-ups artifact:" in result.stdout

    decisions_dir = vault / "03_decisions"
    inbox_dir = vault / "00_inbox"
    decision_files = list(decisions_dir.glob("meeting_team-sync-2026-02-10_*.md"))
    followup_files = list(inbox_dir.glob("meeting_followups_team-sync-2026-02-10_*.md"))
    ping_files = list(inbox_dir.glob("meeting_pings_team-sync-2026-02-10_*.md"))
    assert len(decision_files) == 1
    assert len(followup_files) == 1
    assert len(ping_files) == 1

    settings = get_settings()
    with sqlite3.connect(db_path_for(StateDatabase.KNOWLEDGE, settings.paths.db_path)) as conn:
        decision_count = conn.execute("SELECT COUNT(*) FROM decision_catalog").fetchone()[0]
    with sqlite3.connect(db_path_for(StateDatabase.WORK, settings.paths.db_path)) as conn:
        task_count = conn.execute("SELECT COUNT(*) FROM scheduled_tasks").fetchone()[0]
        commitment_count = conn.execute("SELECT COUNT(*) FROM commitments").fetchone()[0]
    with sqlite3.connect(db_path_for(StateDatabase.RUNTIME, settings.paths.db_path)) as conn:
        runtime_count = conn.execute(
            "SELECT COUNT(*) FROM decision_records WHERE decision_key = 'myra.meeting.extract'"
        ).fetchone()[0]
        extractor_count = conn.execute(
            "SELECT COUNT(*) FROM decision_records WHERE decision_key = 'myra.meeting.extractor'"
        ).fetchone()[0]
        verifier_count = conn.execute(
            "SELECT COUNT(*) FROM decision_records WHERE decision_key = 'myra.meeting.verifier'"
        ).fetchone()[0]
        planner_count = conn.execute(
            "SELECT COUNT(*) FROM decision_records WHERE decision_key = 'myra.meeting.planner'"
        ).fetchone()[0]
        notifier_count = conn.execute(
            "SELECT COUNT(*) FROM decision_records WHERE decision_key = 'myra.meeting.notifier'"
        ).fetchone()[0]

    assert decision_count == 1
    assert task_count == 2
    assert commitment_count == 2
    assert runtime_count == 1
    assert extractor_count == 1
    assert verifier_count == 1
    assert planner_count == 1
    assert notifier_count == 1


def test_meeting_close_command_persists_closure_outputs(test_env) -> None:
    vault = test_env["vault"]
    transcript = vault / "planning_sync.md"
    transcript.write_text(
        """
# Planning Sync

Decisions:
- Decision: Keep launch scope focused on the internal beta because support coverage is thin

Actions:
- Action: @alice to finalize the beta checklist due: 2026-02-28 priority: high
- Follow-up: @bob to draft the internal launch note by 2026-03-01

Questions:
- Open question: Do we need a separate ops dry run?
""".strip(),
        encoding="utf-8",
    )

    result = runner.invoke(
        app,
        [
            "meeting",
            "close",
            str(transcript),
            "--meeting-title",
            "Planning Sync",
            "--meeting-date",
            "2026-02-18",
            "--project",
            "beta",
            "--engine",
            "local",
        ],
    )
    assert result.exit_code == 0
    assert "Closed meeting:" in result.stdout
    assert "Decision artifact:" in result.stdout
    assert "Follow-ups artifact:" in result.stdout

    decisions_dir = vault / "03_decisions"
    inbox_dir = vault / "00_inbox"
    decision_files = list(decisions_dir.glob("meeting_planning-sync-2026-02-18_*.md"))
    followup_files = list(inbox_dir.glob("meeting_followups_planning-sync-2026-02-18_*.md"))
    ping_files = list(inbox_dir.glob("meeting_pings_planning-sync-2026-02-18_*.md"))
    assert len(decision_files) == 1
    assert len(followup_files) == 1
    assert len(ping_files) == 1

    settings = get_settings()
    with sqlite3.connect(db_path_for(StateDatabase.WORK, settings.paths.db_path)) as conn:
        task_count = conn.execute("SELECT COUNT(*) FROM scheduled_tasks").fetchone()[0]
        commitment_count = conn.execute("SELECT COUNT(*) FROM commitments").fetchone()[0]
    with sqlite3.connect(db_path_for(StateDatabase.RUNTIME, settings.paths.db_path)) as conn:
        runtime_count = conn.execute(
            "SELECT COUNT(*) FROM decision_records WHERE decision_key = 'myra.meeting.extract'"
        ).fetchone()[0]

    assert task_count == 2
    assert commitment_count == 2
    assert runtime_count == 1


def test_meeting_close_json_reports_artifacts_and_counts(test_env) -> None:
    vault = test_env["vault"]
    transcript = vault / "json_sync.md"
    transcript.write_text(
        """
# JSON Sync

Decisions:
- Decision: Keep the rollout to one pilot team

Actions:
- Action: @alice to confirm the checklist due: 2026-03-05

Questions:
- Open question: Do we need stakeholder signoff?
""".strip(),
        encoding="utf-8",
    )

    result = runner.invoke(
        app,
        [
            "meeting",
            "close",
            str(transcript),
            "--meeting-title",
            "JSON Sync",
            "--meeting-date",
            "2026-03-02",
            "--engine",
            "local",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["meeting_title"] == "JSON Sync"
    assert payload["meeting_date"] == "2026-03-02"
    assert payload["decisions_count"] == 1
    assert payload["actions_count"] == 1
    assert payload["questions_count"] == 1
    assert payload["task_count"] == 1
    assert payload["commitment_count"] == 1
    assert payload["decision_artifact"].endswith(".md")
    assert payload["followups_artifact"].endswith(".md")
    assert len(payload["created_commitments"]) == 1
    assert payload["created_commitments"][0]["commitment_id"].startswith("com_")
    assert payload["created_commitments"][0]["extraction_mode"] == "local_agents"
    assert payload["created_commitments"][0]["meeting_engine"] == "local"
    assert payload["created_commitments"][0]["extraction_confidence"] == 0.88
    assert payload["created_commitments"][0]["evidence_text"]


def test_decisions_meeting_persists_commitment_provenance_metadata(test_env) -> None:
    vault = test_env["vault"]
    transcript = vault / "provenance_sync.md"
    transcript.write_text(
        """
# Provenance Sync

Decisions:
- Decision: Keep the beta limited to internal users

Actions:
- Action: @alice to send the updated checklist due: 2026-03-08 priority: high

Questions:
- Open question: Do we need another dry run?
""".strip(),
        encoding="utf-8",
    )

    result = runner.invoke(
        app,
        [
            "meeting",
            "close",
            str(transcript),
            "--meeting-title",
            "Provenance Sync",
            "--meeting-date",
            "2026-03-04",
            "--engine",
            "local",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    commitment_id = payload["created_commitments"][0]["commitment_id"]

    settings = get_settings()
    store = ProjectStore(settings.paths.db_path)
    commitment = next(
        row
        for row in store.list_commitments(origin_type="meeting")
        if row["commitment_id"] == commitment_id
    )
    metadata = commitment["metadata"]

    assert metadata["meeting_title"] == "Provenance Sync"
    assert metadata["meeting_date"] == "2026-03-04"
    assert metadata["meeting_engine"] == "local"
    assert metadata["extraction_mode"] == "local_agents"
    assert metadata["extraction_confidence"] == 0.88
    assert metadata["verifier_confidence"] == 0.88
    assert metadata["extractor_confidence"] == 0.9
    assert metadata["planner_confidence"] == 0.84
    assert metadata["commitment_keywords"]
    assert metadata["evidence_text"]


def test_meeting_prep_json_combines_event_and_attendee_mail(test_env) -> None:
    settings = get_settings()

    class FakeGCal:
        def list_events(self, *, days_ahead: int):
            assert days_ahead == 7
            return [
                CalendarEvent(
                    id="evt_1",
                    summary="Customer Review",
                    description="Review rollout blockers",
                    start="2026-04-10T09:00:00Z",
                    end="2026-04-10T09:30:00Z",
                    location="Zoom",
                    attendees=["alice@example.com", "bob@example.com"],
                    calendar_id="primary",
                    html_link="https://calendar.example.com/evt_1",
                )
            ]

    class FakeGmail:
        def list_messages(self, *, max_results: int, query: str):
            if "alice@example.com" in query:
                return [{"id": "msg_1"}]
            return []

        def get_message(self, message_id: str) -> GmailMessage:
            assert message_id == "msg_1"
            return GmailMessage(
                id="msg_1",
                thread_id="thr_1",
                subject="Customer review prep",
                sender="alice@example.com",
                recipient="me@example.com",
                date="2026-04-09T08:00:00Z",
                snippet="Please review the rollout blockers before tomorrow.",
                body_text="Please review the rollout blockers before tomorrow.",
                labels=["INBOX"],
            )

    patched_settings = SimpleNamespace(
        paths=SimpleNamespace(db_path=settings.paths.db_path),
        connectors=SimpleNamespace(
            gcal=SimpleNamespace(enabled=True),
            gmail=SimpleNamespace(enabled=True),
        ),
    )

    with (
        patch("brain.cli.meeting_cmd.get_settings", return_value=patched_settings),
        patch("brain.connectors.gcal.GCalConnector.from_settings", return_value=FakeGCal()),
        patch("brain.connectors.gmail.GmailConnector.from_settings", return_value=FakeGmail()),
    ):
        result = runner.invoke(app, ["meeting", "prep", "customer", "--json"])

    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["selected_event"]["id"] == "evt_1"
    assert payload["selected_event"]["summary"] == "Customer Review"
    assert payload["summary"]["attendee_count"] == 2
    assert payload["summary"]["email_count"] == 1
    assert payload["recent_emails"][0]["subject"] == "Customer review prep"
    assert payload["sources"][0]["source"] == "gcal"
    assert payload["sources"][0]["status"] == "ok"
    assert payload["sources"][1]["source"] == "gmail"
    assert payload["sources"][1]["status"] == "ok"


def test_meeting_prep_includes_project_continuity(test_env) -> None:
    runner.invoke(app, ["projects", "create", "Alpha"], catch_exceptions=False)
    settings = get_settings()
    store = ProjectStore(settings.paths.db_path)
    project_row = store.list_projects()[0]
    project_id = project_row["project_id"]
    store.create_task(
        title="Finalize launch checklist",
        project_id=project_id,
        owner="alice",
        due_date="2026-04-12",
        priority="high",
    )

    transcript = test_env["vault"] / "alpha_sync.md"
    transcript.write_text(
        """
# Alpha Sync

Decisions:
- Decision: Keep the launch gated to internal beta users

Actions:
- Action: @alice to finalize launch checklist due: 2026-04-12 priority: high
""".strip(),
        encoding="utf-8",
    )
    closed = runner.invoke(
        app,
        [
            "meeting",
            "close",
            str(transcript),
            "--meeting-title",
            "Alpha Sync",
            "--meeting-date",
            "2026-04-09",
            "--project",
            "Alpha",
            "--project-id",
            project_id,
            "--engine",
            "local",
        ],
    )
    assert closed.exit_code == 0, closed.stdout

    class FakeGCal:
        def list_events(self, *, days_ahead: int):
            return [
                CalendarEvent(
                    id="evt_alpha",
                    summary="Alpha customer prep",
                    description="Prep for customer walkthrough",
                    start="2026-04-10T11:00:00Z",
                    end="2026-04-10T11:30:00Z",
                    location="Room 2",
                    attendees=["pm@example.com"],
                    calendar_id="primary",
                    html_link="",
                )
            ]

    patched_settings = SimpleNamespace(
        paths=SimpleNamespace(db_path=settings.paths.db_path),
        connectors=SimpleNamespace(
            gcal=SimpleNamespace(enabled=True),
            gmail=SimpleNamespace(enabled=False),
        ),
    )

    with (
        patch("brain.cli.meeting_cmd.get_settings", return_value=patched_settings),
        patch("brain.connectors.gcal.GCalConnector.from_settings", return_value=FakeGCal()),
    ):
        result = runner.invoke(
            app,
            [
                "meeting",
                "prep",
                "alpha",
                "--project-id",
                project_id,
                "--project",
                "Alpha",
                "--json",
            ],
        )

    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["project_context"]["project_id"] == project_id
    assert payload["project_context"]["summary"]["open_commitment_count"] >= 1
    assert payload["project_context"]["summary"]["open_task_count"] >= 1
    assert payload["project_context"]["summary"]["decision_count"] >= 1
    assert payload["project_context"]["latest_meeting"]["meeting_title"] == "Alpha Sync"
    assert payload["sources"][-1]["source"] == "project"
    assert payload["sources"][-1]["status"] == "ok"


def test_meeting_prep_rejects_missing_event(test_env) -> None:
    settings = get_settings()

    class FakeGCal:
        def list_events(self, *, days_ahead: int):
            return []

    patched_settings = SimpleNamespace(
        paths=SimpleNamespace(db_path=settings.paths.db_path),
        connectors=SimpleNamespace(
            gcal=SimpleNamespace(enabled=True),
            gmail=SimpleNamespace(enabled=False),
        ),
    )

    with (
        patch("brain.cli.meeting_cmd.get_settings", return_value=patched_settings),
        patch("brain.connectors.gcal.GCalConnector.from_settings", return_value=FakeGCal()),
    ):
        result = runner.invoke(app, ["meeting", "prep", "--json"])

    assert result.exit_code == 1
    assert "No matching upcoming meeting found." in result.stdout


def test_decisions_meeting_rejects_invalid_date(test_env) -> None:
    vault = test_env["vault"]
    transcript = vault / "bad_date_sync.md"
    transcript.write_text("Decision: Keep local-first", encoding="utf-8")

    result = runner.invoke(
        app,
        [
            "decisions",
            "meeting",
            str(transcript),
            "--meeting-date",
            "02/10/2026",
        ],
    )
    assert result.exit_code == 1
    assert "Invalid --meeting-date" in result.stdout


def test_decisions_meeting_rejects_invalid_engine(test_env) -> None:
    vault = test_env["vault"]
    transcript = vault / "bad_engine_sync.md"
    transcript.write_text("Decision: Keep local-first", encoding="utf-8")

    result = runner.invoke(
        app,
        [
            "decisions",
            "meeting",
            str(transcript),
            "--engine",
            "wrong",
        ],
    )
    assert result.exit_code == 1
    assert "Invalid engine" in result.stdout
