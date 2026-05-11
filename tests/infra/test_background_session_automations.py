"""CLI and runtime tests for recurring background-session automations."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from brain.background_sessions.automations import BackgroundSessionAutomationStore
from brain.background_sessions.store import BackgroundSessionStore
from brain.cli import app
from brain.cli._factory import _ensure_initialized

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _payload(stdout: str) -> dict:
    data = json.loads(stdout.strip())
    assert isinstance(data, dict)
    return data


def _fake_workflow_row(workflow_id: str = "context_qa") -> SimpleNamespace:
    spec = SimpleNamespace(
        id=workflow_id,
        title="Context QA",
        description="Run context QA checks",
        version="1.0.0",
    )
    return SimpleNamespace(spec=spec, source_path="/tmp/context_qa.yaml")


def test_session_automations_create_list_show_and_delete(test_env) -> None:
    created = runner.invoke(
        app,
        [
            "sessions",
            "automations",
            "create",
            "Scout Inbox",
            "--prompt",
            "Review stale inbox items",
            "--schedule",
            "interval:900",
            "--json",
        ],
    )
    assert created.exit_code == 0
    created_payload = _payload(created.stdout)
    automation_id = str(created_payload["automation_id"])
    assert created_payload["status"] == "active"
    assert created_payload["engine"] == "native"

    listed = runner.invoke(app, ["sessions", "automations", "list", "--json"])
    assert listed.exit_code == 0
    listed_payload = _payload(listed.stdout)
    assert int(listed_payload["count"]) == 1
    assert listed_payload["automations"][0]["automation_id"] == automation_id

    shown = runner.invoke(app, ["sessions", "automations", "show", automation_id, "--json"])
    assert shown.exit_code == 0
    shown_payload = _payload(shown.stdout)
    assert shown_payload["name"] == "Scout Inbox"

    deleted = runner.invoke(
        app,
        ["sessions", "automations", "delete", automation_id, "--json"],
    )
    assert deleted.exit_code == 0
    assert _payload(deleted.stdout)["deleted"] is True


def test_session_automations_run_due_with_task_and_workflow_context(test_env, monkeypatch) -> None:
    monkeypatch.setattr(
        "brain.background_sessions.runtime.spawn_session_worker",
        lambda session_id, cwd=None, **_kwargs: SimpleNamespace(pid=4321),
    )
    monkeypatch.setattr(
        "brain.background_sessions.automations.WorkflowRegistry.get_workflow",
        lambda self, workflow_id, include_disabled=False: _fake_workflow_row(workflow_id),
    )

    created = runner.invoke(
        app,
        [
            "sessions",
            "automations",
            "create",
            "Scout Planner",
            "--prompt",
            "Inspect the planner backlog and report stale issues",
            "--schedule",
            "interval:60",
            "--task-title",
            "Planner follow-up",
            "--workflow-id",
            "context_qa",
            "--workflow-inputs-json",
            '{"query":"planner backlog"}',
            "--json",
        ],
    )
    assert created.exit_code == 0
    created_payload = _payload(created.stdout)
    automation_id = str(created_payload["automation_id"])

    due_as_of = (
        datetime.fromisoformat(created_payload["next_run_at"].replace("Z", "+00:00")).astimezone(
            timezone.utc
        )
        + timedelta(seconds=1)
    ).isoformat()

    due_run = runner.invoke(
        app,
        [
            "sessions",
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
    run_payload = due_payload["runs"][0]
    assert run_payload["automation"]["automation_id"] == automation_id
    assert run_payload["task"]["title"] == "Planner follow-up"
    assert run_payload["workflow"]["workflow_id"] == "context_qa"
    assert run_payload["session"]["status"] == "queued"

    session_id = str(run_payload["session"]["session_id"])
    settings = _ensure_initialized()
    session_store = BackgroundSessionStore(settings.paths.db_path)
    session_row = session_store.get(session_id)
    assert session_row is not None
    assert session_row.metadata["automation_id"] == automation_id
    assert session_row.metadata["workflow_id"] == "context_qa"
    assert session_row.metadata["task_id"]
    assert "Workflow context:" in session_row.goal
    assert "Scheduled task context:" in session_row.goal

    automation_row = BackgroundSessionAutomationStore(settings.paths.state_dir).get(automation_id)
    assert automation_row is not None
    assert automation_row.last_session_id == session_id
    assert automation_row.last_task_id


def test_session_automations_sleep_time_sets_governed_lane_metadata(test_env, monkeypatch) -> None:
    monkeypatch.setattr(
        "brain.background_sessions.runtime.spawn_session_worker",
        lambda session_id, cwd=None, **_kwargs: SimpleNamespace(pid=9876),
    )

    created = runner.invoke(
        app,
        [
            "sessions",
            "automations",
            "create",
            "Nightly Memory Pass",
            "--prompt",
            "Review recent history and propose durable memory updates",
            "--schedule",
            "interval:300",
            "--sleep-time",
            "--json",
        ],
    )
    assert created.exit_code == 0
    created_payload = _payload(created.stdout)
    assert created_payload["scout_kind"] == "sleep_time"

    run_result = runner.invoke(
        app,
        [
            "sessions",
            "automations",
            "run",
            str(created_payload["automation_id"]),
            "--dry-run",
            "--json",
        ],
    )
    assert run_result.exit_code == 0
    run_payload = _payload(run_result.stdout)
    request = run_payload["session_request"]
    assert request["metadata"]["sleep_time"] is True
    assert request["metadata"]["scout_kind"] == "sleep_time"
    assert "governed sleep-time pass" in request["goal"].lower()
