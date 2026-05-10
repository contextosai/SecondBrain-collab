"""CLI tests for workflow-native recurring automations."""

from __future__ import annotations
import pytest

import json
from datetime import datetime, timedelta, timezone

from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _payload(stdout: str) -> dict:
    data = json.loads(stdout.strip())
    assert isinstance(data, dict)
    return data


def test_workflow_automations_create_list_show_and_delete(test_env) -> None:
    created = runner.invoke(
        app,
        [
            "workflow",
            "automations",
            "create",
            "Morning Review",
            "--prompt",
            "Review open loops and stale commitments",
            "--schedule",
            "interval:3600",
            "--json",
        ],
    )
    assert created.exit_code == 0
    created_payload = _payload(created.stdout)
    automation_id = str(created_payload["automation_id"])
    assert created_payload["status"] == "active"
    assert created_payload["next_run_at"]

    listed = runner.invoke(app, ["workflow", "automations", "list", "--json"])
    assert listed.exit_code == 0
    listed_payload = _payload(listed.stdout)
    assert int(listed_payload["count"]) == 1
    assert listed_payload["automations"][0]["automation_id"] == automation_id

    shown = runner.invoke(app, ["workflow", "automations", "show", automation_id, "--json"])
    assert shown.exit_code == 0
    shown_payload = _payload(shown.stdout)
    assert shown_payload["name"] == "Morning Review"

    deleted = runner.invoke(app, ["workflow", "automations", "delete", automation_id, "--json"])
    assert deleted.exit_code == 0
    deleted_payload = _payload(deleted.stdout)
    assert deleted_payload["deleted"] is True


def test_workflow_automations_run_due_pause_and_resume(test_env) -> None:
    created = runner.invoke(
        app,
        [
            "workflow",
            "automations",
            "create",
            "Immediate Review",
            "--prompt",
            "Summarize the inbox and create a review task",
            "--schedule",
            "interval:60",
            "--paused",
            "--json",
        ],
    )
    assert created.exit_code == 0
    created_payload = _payload(created.stdout)
    automation_id = str(created_payload["automation_id"])
    assert created_payload["status"] == "paused"
    assert created_payload["next_run_at"] is None

    resumed = runner.invoke(app, ["workflow", "automations", "resume", automation_id, "--json"])
    assert resumed.exit_code == 0
    resumed_payload = _payload(resumed.stdout)
    assert resumed_payload["status"] == "active"
    assert resumed_payload["next_run_at"]
    due_as_of = (
        datetime.fromisoformat(resumed_payload["next_run_at"].replace("Z", "+00:00")).astimezone(
            timezone.utc
        )
        + timedelta(seconds=1)
    ).isoformat()

    preview = runner.invoke(
        app,
        [
            "workflow",
            "automations",
            "run",
            automation_id,
            "--dry-run",
            "--as-of",
            "2026-04-14T09:00:00+00:00",
            "--json",
        ],
    )
    assert preview.exit_code == 0
    preview_payload = _payload(preview.stdout)
    assert preview_payload["task_preview"]["title"] == "Immediate Review"

    due_run = runner.invoke(
        app,
        [
            "workflow",
            "automations",
            "run",
            "--due-only",
            "--as-of",
            due_as_of,
            "--json",
        ],
    )
    assert due_run.exit_code == 0
    due_payload = _payload(due_run.stdout)
    assert due_payload["count"] == 1
    task_payload = due_payload["runs"][0]["task"]
    assert task_payload["title"] == "Immediate Review"

    paused = runner.invoke(app, ["workflow", "automations", "pause", automation_id, "--json"])
    assert paused.exit_code == 0
    paused_payload = _payload(paused.stdout)
    assert paused_payload["status"] == "paused"
    assert paused_payload["next_run_at"] is None
