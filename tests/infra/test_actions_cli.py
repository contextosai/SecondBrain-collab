from __future__ import annotations
import pytest

import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import patch

from typer.testing import CliRunner

from brain.cli import app
from brain.cli._factory import _ensure_initialized
from brain.config import get_settings
from brain.drafts import DraftManager, DraftStatus
from brain.db.topology import StateDatabase, db_path_for

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_meeting_close_a2a_pings_queue_governed_action_until_approved(test_env):
    settings = get_settings()
    transcript = test_env["vault"] / "governed_sync.md"
    transcript.write_text(
        """
# Governed Sync

Decisions:
- Decision: Keep the launch internal for one more week

Actions:
- Action: @alice to send the internal launch note due: 2026-04-12 priority: high
""".strip(),
        encoding="utf-8",
    )

    patched_settings = SimpleNamespace(
        paths=settings.paths,
        proactivity=SimpleNamespace(level="advisor"),
    )
    with patch("brain.cli.meeting_cmd.get_settings", return_value=patched_settings):
        result = runner.invoke(
            app,
            [
                "meeting",
                "close",
                str(transcript),
                "--meeting-title",
                "Governed Sync",
                "--meeting-date",
                "2026-04-09",
                "--engine",
                "local",
                "--a2a-pings",
                "--json",
            ],
        )

    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["governed_action_count"] == 1
    action_id = payload["governed_actions"][0]["action_id"]
    assert payload["governed_actions"][0]["status"] == "pending_approval"
    assert payload["governed_actions"][0]["approval_status"] == "pending"

    with sqlite3.connect(db_path_for(StateDatabase.RUNTIME, settings.paths.db_path)) as conn:
        queued_messages = conn.execute("SELECT COUNT(*) FROM a2a_messages").fetchone()[0]
    assert queued_messages == 0

    approve = runner.invoke(app, ["actions", "approve", action_id, "--json"])
    assert approve.exit_code == 0, approve.stdout
    approved_payload = json.loads(approve.stdout)
    assert approved_payload["status"] == "executed"
    assert approved_payload["approval_status"] == "approved"
    assert approved_payload["result_ref"].startswith("a2a_")

    with sqlite3.connect(db_path_for(StateDatabase.RUNTIME, settings.paths.db_path)) as conn:
        queued_messages = conn.execute("SELECT COUNT(*) FROM a2a_messages").fetchone()[0]
        approval_rows = conn.execute(
            "SELECT COUNT(*) FROM approval_records WHERE subject_id = ?",
            (action_id,),
        ).fetchone()[0]
    assert queued_messages == 1
    assert approval_rows == 1

    shown = runner.invoke(app, ["actions", "show", action_id, "--json"])
    assert shown.exit_code == 0, shown.stdout
    shown_payload = json.loads(shown.stdout)
    assert shown_payload["approval_status"] == "approved"
    assert shown_payload["approvals"][0]["decision"] == "approved"


def test_actions_deny_marks_pending_action_denied(test_env):
    _ensure_initialized()
    settings = get_settings()
    from brain.actions import GovernedActionStore

    store = GovernedActionStore(settings.paths.db_path)
    record = store.create_action(
        action_type="a2a_publish",
        title="Send follow-up ping to alice",
        target="alice",
        status="pending_approval",
        requires_approval=True,
        approval_gate="human_review",
        approval_status="pending",
        source_type="meeting_close",
        source_ref="/tmp/meeting.md",
        metadata={
            "from_agent": "meeting_close",
            "to_agent": "alice",
            "task": "meeting.followup",
            "payload": {"meeting_title": "Alpha Sync"},
            "correlation_id": "meeting:alpha-sync",
        },
    )

    denied = runner.invoke(app, ["actions", "deny", record.action_id, "--json"])
    assert denied.exit_code == 0, denied.stdout
    payload = json.loads(denied.stdout)
    assert payload["status"] == "denied"
    assert payload["approval_status"] == "denied"


def test_actions_approve_refuses_already_resolved_action(test_env):
    _ensure_initialized()
    settings = get_settings()
    from brain.actions import GovernedActionStore

    store = GovernedActionStore(settings.paths.db_path)
    record = store.create_action(
        action_type="a2a_publish",
        title="Send one follow-up ping",
        target="alice",
        status="pending_approval",
        requires_approval=True,
        approval_gate="human_review",
        approval_status="pending",
        metadata={
            "from_agent": "meeting_close",
            "to_agent": "alice",
            "task": "meeting.followup",
            "payload": {"meeting_title": "One-shot Sync"},
        },
    )

    first = runner.invoke(app, ["actions", "approve", record.action_id, "--json"])
    assert first.exit_code == 0, first.stdout

    second = runner.invoke(app, ["actions", "approve", record.action_id, "--json"])
    assert second.exit_code == 1
    assert "already resolved" in second.stdout

    with sqlite3.connect(db_path_for(StateDatabase.RUNTIME, settings.paths.db_path)) as conn:
        queued_messages = conn.execute("SELECT COUNT(*) FROM a2a_messages").fetchone()[0]
    assert queued_messages == 1


def test_actions_approve_executes_governed_draft_send(test_env):
    _ensure_initialized()
    settings = get_settings()
    manager = DraftManager(
        vault_root=test_env["vault"],
        active_dir=settings.drafts.active_dir,
        sent_dir=settings.drafts.sent_dir,
        expired_dir=settings.drafts.expired_dir,
        expiry_days=settings.drafts.expiry_days,
    )
    draft = manager.create(
        to="recipient@example.com",
        subject="Approval-backed send",
        body="Please review and send.",
        context="approval_test",
    )

    queued = runner.invoke(
        app,
        [
            "drafts",
            "send",
            draft.id,
            "--governed",
            "--json",
        ],
    )
    assert queued.exit_code == 0, queued.stdout
    queued_payload = json.loads(queued.stdout)
    action_id = queued_payload["action_id"]

    class FakeGmail:
        def send_message(self, *, to: str, subject: str, body: str):
            assert to == "recipient@example.com"
            assert subject == "Approval-backed send"
            assert "Please review and send." in body
            return {"id": "gmail_msg_123"}

    with patch("brain.connectors.gmail.GmailConnector.from_settings", return_value=FakeGmail()):
        approved = runner.invoke(app, ["actions", "approve", action_id, "--json"])

    assert approved.exit_code == 0, approved.stdout
    approved_payload = json.loads(approved.stdout)
    assert approved_payload["status"] == "executed"
    assert approved_payload["approval_status"] == "approved"
    assert approved_payload["result_ref"] == "gmail_msg_123"

    refreshed = manager.get(draft.id)
    assert refreshed is not None
    assert refreshed.status == DraftStatus.SENT


def test_actions_approve_marks_failed_when_supported_execution_raises(test_env):
    _ensure_initialized()
    settings = get_settings()
    manager = DraftManager(
        vault_root=test_env["vault"],
        active_dir=settings.drafts.active_dir,
        sent_dir=settings.drafts.sent_dir,
        expired_dir=settings.drafts.expired_dir,
        expiry_days=settings.drafts.expiry_days,
    )
    draft = manager.create(
        to="recipient@example.com",
        subject="Failure-backed send",
        body="This send should fail.",
        context="failure_test",
    )

    queued = runner.invoke(app, ["drafts", "send", draft.id, "--governed", "--json"])
    assert queued.exit_code == 0, queued.stdout
    action_id = json.loads(queued.stdout)["action_id"]

    class FailingGmail:
        def send_message(self, *, to: str, subject: str, body: str):
            _ = (to, subject, body)
            raise RuntimeError("smtp unavailable")

    with patch("brain.connectors.gmail.GmailConnector.from_settings", return_value=FailingGmail()):
        approved = runner.invoke(app, ["actions", "approve", action_id, "--json"])

    assert approved.exit_code == 1
    from brain.actions import GovernedActionStore

    action = GovernedActionStore(settings.paths.db_path).get_action(action_id)
    assert action is not None
    assert action.status == "failed"
    assert action.approval_status == "approved"
    assert action.metadata["failure_error"] == "smtp unavailable"

    refreshed = manager.get(draft.id)
    assert refreshed is not None
    assert refreshed.status == DraftStatus.ACTIVE


def test_actions_show_includes_draft_send_preview(test_env):
    _ensure_initialized()
    settings = get_settings()
    manager = DraftManager(
        vault_root=test_env["vault"],
        active_dir=settings.drafts.active_dir,
        sent_dir=settings.drafts.sent_dir,
        expired_dir=settings.drafts.expired_dir,
        expiry_days=settings.drafts.expiry_days,
    )
    draft = manager.create(
        to="preview@example.com",
        subject="Preview this send",
        body="This is the body of the draft that should be previewed.",
        context="preview_test",
    )

    queued = runner.invoke(app, ["drafts", "send", draft.id, "--governed", "--json"])
    assert queued.exit_code == 0, queued.stdout
    action_id = json.loads(queued.stdout)["action_id"]

    shown = runner.invoke(app, ["actions", "show", action_id, "--json"])
    assert shown.exit_code == 0, shown.stdout
    payload = json.loads(shown.stdout)
    assert payload["draft_preview"]["draft_id"] == draft.id
    assert payload["draft_preview"]["to"] == "preview@example.com"
    assert payload["draft_preview"]["subject"] == "Preview this send"
    assert "should be previewed" in payload["draft_preview"]["body_preview"]


def test_actions_approve_executes_commitment_reminder_and_updates_commitment(test_env):
    _ensure_initialized()
    settings = get_settings()
    from brain.projects.store import ProjectStore

    project_store = ProjectStore(settings.paths.db_path)
    project = project_store.create_project("Gamma")
    commitment = project_store.create_commitment(
        title="Check in with gamma owner",
        project_id=project.project_id,
        owner="alice",
        due_date="2026-04-13",
        origin_type="meeting",
        origin_ref="/tmp/gamma.md",
    )

    queued = runner.invoke(app, ["commitments", "remind", commitment.commitment_id, "--json"])
    assert queued.exit_code == 0, queued.stdout
    action_id = json.loads(queued.stdout)["action_id"]

    approved = runner.invoke(app, ["actions", "approve", action_id, "--json"])
    assert approved.exit_code == 0, approved.stdout
    payload = json.loads(approved.stdout)
    assert payload["status"] == "executed"
    assert payload["approval_status"] == "approved"
    assert payload["result_ref"].startswith("a2a_")

    refreshed = project_store.get_commitment(commitment.commitment_id)
    assert refreshed is not None
    assert refreshed.status == "in_progress"
    assert refreshed.metadata["reminder_state"] == "sent"
    assert refreshed.metadata["last_governed_action_id"] == action_id

    shown = runner.invoke(app, ["actions", "show", action_id, "--json"])
    assert shown.exit_code == 0, shown.stdout
    shown_payload = json.loads(shown.stdout)
    assert shown_payload["commitment_preview"]["commitment_id"] == commitment.commitment_id
    assert shown_payload["commitment_preview"]["title"] == "Check in with gamma owner"


def test_actions_deny_updates_linked_commitment_reminder_state(test_env):
    _ensure_initialized()
    settings = get_settings()
    from brain.projects.store import ProjectStore

    project_store = ProjectStore(settings.paths.db_path)
    commitment = project_store.create_commitment(
        title="Ping delayed owner",
        owner="bob",
        due_date="2026-04-14",
        origin_type="meeting",
        origin_ref="/tmp/delta.md",
    )

    queued = runner.invoke(app, ["commitments", "remind", commitment.commitment_id, "--json"])
    assert queued.exit_code == 0, queued.stdout
    action_id = json.loads(queued.stdout)["action_id"]

    denied = runner.invoke(app, ["actions", "deny", action_id, "--json"])
    assert denied.exit_code == 0, denied.stdout
    payload = json.loads(denied.stdout)
    assert payload["status"] == "denied"
    assert payload["approval_status"] == "denied"

    refreshed = project_store.get_commitment(commitment.commitment_id)
    assert refreshed is not None
    assert refreshed.status == "open"
    assert refreshed.metadata["reminder_state"] == "denied"
    assert refreshed.metadata["last_governed_action_id"] == action_id
