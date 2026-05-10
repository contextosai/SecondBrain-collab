"""Tests for the commitments CLI surface."""

from __future__ import annotations
import pytest

import json

from typer.testing import CliRunner

from brain.cli import app
from brain.cli._factory import _ensure_initialized
from brain.config import get_settings
from brain.projects.store import ProjectStore

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_commitments_list_and_done_sync_task_status(test_env) -> None:
    _ensure_initialized()
    settings = get_settings()
    store = ProjectStore(settings.paths.db_path)
    project = store.create_project("Alpha")
    task = store.create_task(
        title="Send follow-up",
        project_id=project.project_id,
        owner="alice",
        due_date="2026-04-12",
    )
    commitment = store.create_commitment(
        title="Send follow-up",
        task_id=task.task_id,
        project_id=project.project_id,
        owner="alice",
        due_date="2026-04-12",
        origin_type="meeting",
        origin_ref="/tmp/meeting.md",
    )

    listed = runner.invoke(app, ["commitments", "list"])
    assert listed.exit_code == 0, listed.stdout
    assert commitment.commitment_id in listed.stdout
    assert "Send follow-up" in listed.stdout

    shown = runner.invoke(app, ["commitments", "show", commitment.commitment_id])
    assert shown.exit_code == 0, shown.stdout
    assert commitment.commitment_id in shown.stdout
    assert "Origin: meeting /tmp/meeting.md" in shown.stdout

    done = runner.invoke(app, ["commitments", "done", commitment.commitment_id])
    assert done.exit_code == 0, done.stdout
    assert "Commitment marked done" in done.stdout

    stored = store.get_commitment(commitment.commitment_id)
    assert stored is not None
    assert stored.status == "done"
    assert store.list_tasks(project_id=project.project_id)[0]["status"] == "done"


def test_commitments_remind_queues_governed_action_and_show_links_it(test_env) -> None:
    _ensure_initialized()
    settings = get_settings()
    store = ProjectStore(settings.paths.db_path)
    project = store.create_project("Beta")
    commitment = store.create_commitment(
        title="Follow up with beta owner",
        project_id=project.project_id,
        owner="alice",
        due_date="2026-04-12",
        origin_type="meeting",
        origin_ref="/tmp/beta.md",
    )

    queued = runner.invoke(app, ["commitments", "remind", commitment.commitment_id, "--json"])
    assert queued.exit_code == 0, queued.stdout
    payload = json.loads(queued.stdout)
    assert payload["commitment_id"] == commitment.commitment_id
    assert payload["status"] == "pending_approval"
    assert payload["approval_status"] == "pending"

    shown = runner.invoke(app, ["commitments", "show", commitment.commitment_id, "--json"])
    assert shown.exit_code == 0, shown.stdout
    show_payload = json.loads(shown.stdout)
    assert show_payload["metadata"]["reminder_state"] == "pending"
    assert show_payload["governed_actions"][0]["action_id"] == payload["action_id"]


def test_commitments_remind_conversations_queues_due_email_promises(test_env) -> None:
    _ensure_initialized()
    settings = get_settings()
    store = ProjectStore(settings.paths.db_path)
    commitment = store.create_commitment(
        title="Share the updated timeline",
        owner="alice",
        owner_person_id="person_alice",
        due_date="2026-04-19",
        origin_type="conversation",
        origin_ref="email_thread_thr_1",
        metadata={"conversation_id": "email_thread_thr_1"},
    )

    queued = runner.invoke(app, ["commitments", "remind-conversations", "--json"])
    assert queued.exit_code == 0, queued.stdout
    payload = json.loads(queued.stdout)
    assert payload["eligible_count"] == 1
    assert payload["queued_count"] == 1
    assert payload["items"][0]["commitment_id"] == commitment.commitment_id
    assert payload["items"][0]["status"] == "queued"

    shown = runner.invoke(app, ["commitments", "show", commitment.commitment_id, "--json"])
    assert shown.exit_code == 0, shown.stdout
    show_payload = json.loads(shown.stdout)
    assert show_payload["metadata"]["reminder_state"] == "pending"
    assert show_payload["governed_actions"][0]["action_type"] == "commitment_reminder"


def test_commitments_remind_conversations_skips_pending_or_non_conversation_items(test_env) -> None:
    _ensure_initialized()
    settings = get_settings()
    store = ProjectStore(settings.paths.db_path)
    due_conversation = store.create_commitment(
        title="Send rollout checklist",
        owner="alice",
        due_date="2026-04-19",
        origin_type="conversation",
        origin_ref="email_thread_thr_2",
        metadata={"conversation_id": "email_thread_thr_2", "reminder_state": "pending"},
    )
    store.create_commitment(
        title="Regular meeting follow-up",
        owner="alice",
        due_date="2026-04-19",
        origin_type="meeting",
        origin_ref="/tmp/meeting.md",
    )

    queued = runner.invoke(app, ["commitments", "remind-conversations", "--json"])
    assert queued.exit_code == 0, queued.stdout
    payload = json.loads(queued.stdout)
    assert payload["eligible_count"] == 0
    assert payload["queued_count"] == 0
    assert payload["items"] == []

    shown = runner.invoke(app, ["commitments", "show", due_conversation.commitment_id, "--json"])
    assert shown.exit_code == 0, shown.stdout
    show_payload = json.loads(shown.stdout)
    assert show_payload["metadata"]["reminder_state"] == "pending"


def test_commitments_remind_meetings_queues_due_meeting_commitments(test_env) -> None:
    _ensure_initialized()
    settings = get_settings()
    store = ProjectStore(settings.paths.db_path)
    commitment = store.create_commitment(
        title="Finalize launch checklist",
        owner="alice",
        owner_person_id="person_alice",
        due_date="2026-04-19",
        origin_type="meeting",
        origin_ref="/tmp/meeting.md",
        metadata={
            "meeting_title": "Launch Sync",
            "meeting_engine": "adk",
            "extraction_mode": "adk",
            "extraction_confidence": 0.82,
        },
    )

    queued = runner.invoke(app, ["commitments", "remind-meetings", "--json"])
    assert queued.exit_code == 0, queued.stdout
    payload = json.loads(queued.stdout)
    assert payload["eligible_count"] == 1
    assert payload["queued_count"] == 1
    assert payload["items"][0]["commitment_id"] == commitment.commitment_id
    assert payload["items"][0]["status"] == "queued"
    assert "meeting commitment" in payload["items"][0]["why"]

    shown = runner.invoke(app, ["commitments", "show", commitment.commitment_id, "--json"])
    assert shown.exit_code == 0, shown.stdout
    show_payload = json.loads(shown.stdout)
    assert show_payload["metadata"]["reminder_state"] == "pending"
    assert show_payload["governed_actions"][0]["action_type"] == "commitment_reminder"
