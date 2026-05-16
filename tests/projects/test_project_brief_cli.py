"""Tests for the project continuity brief CLI."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.projects.store import ProjectStore

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_projects_brief_json_assembles_continuity_from_meeting_outputs(test_env) -> None:
    vault = test_env["vault"]
    create_result = runner.invoke(
        app,
        [
            "projects",
            "create",
            "Alpha",
            "--description",
            "Launch alpha",
            "--priority",
            "high",
        ],
    )
    assert create_result.exit_code == 0, create_result.stdout

    settings = get_settings()
    project_store = ProjectStore(settings.paths.db_path)
    project = project_store.get_project(project_store.list_projects()[0]["project_id"])
    assert project is not None

    transcript = vault / "alpha_sync.md"
    transcript.write_text(
        """
# Alpha Sync

Decisions:
- Decision: Keep the alpha rollout internal because support is limited

Actions:
- Action: @alice to finalize the checklist due: 2026-03-10 priority: high
- Follow-up: @bob to draft the internal note by 2026-03-11

Questions:
- Open question: Do we need a dry run?
""".strip(),
        encoding="utf-8",
    )

    close_result = runner.invoke(
        app,
        [
            "meeting",
            "close",
            str(transcript),
            "--meeting-title",
            "Alpha Sync",
            "--meeting-date",
            "2026-03-04",
            "--project",
            project.name,
            "--project-id",
            project.project_id,
            "--engine",
            "local",
        ],
    )
    assert close_result.exit_code == 0, close_result.stdout

    result = runner.invoke(app, ["projects", "brief", project.project_id, "--json"])
    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)

    assert payload["project"]["project_id"] == project.project_id
    assert payload["project"]["name"] == "Alpha"
    assert payload["summary"]["open_commitment_count"] == 2
    assert payload["summary"]["open_task_count"] == 2
    assert payload["summary"]["decision_count"] == 1
    assert payload["summary"]["meeting_count"] == 1
    assert payload["summary"]["context_health_status"] == payload["context_health"]["status"]
    assert isinstance(payload["summary"]["context_health_score"], float)
    assert {row["layer"] for row in payload["context_health"]["layers"]} >= {
        "global_profile",
        "project_instructions",
        "project_knowledge",
    }

    latest_meeting = payload["latest_meeting"]
    assert latest_meeting is not None
    assert latest_meeting["meeting_title"] == "Alpha Sync"
    assert latest_meeting["meeting_date"] == "2026-03-04"
    assert latest_meeting["decision_count"] == 1
    assert latest_meeting["action_count"] == 2
    assert latest_meeting["question_count"] == 1

    assert len(payload["next_actions"]) == 2
    assert payload["next_actions"][0]["commitment_id"].startswith("com_")
    assert payload["recent_decisions"][0]["title"].startswith("Keep the alpha rollout internal")
    assert any("meeting_alpha-sync-2026-03-04_" in path for path in payload["related_artifacts"])
    assert any(
        "meeting_followups_alpha-sync-2026-03-04_" in path for path in payload["related_artifacts"]
    )


def test_projects_brief_text_highlights_latest_meeting_and_next_actions(test_env) -> None:
    create_result = runner.invoke(
        app,
        [
            "projects",
            "create",
            "Beta",
            "--description",
            "Ship beta",
        ],
    )
    assert create_result.exit_code == 0, create_result.stdout

    settings = get_settings()
    project_store = ProjectStore(settings.paths.db_path)
    project = project_store.get_project(project_store.list_projects()[0]["project_id"])
    assert project is not None
    project_store.create_task(
        title="Prepare beta checklist",
        priority="high",
        due_date="2026-03-12",
        project_id=project.project_id,
        owner="alice",
    )
    task_id = project_store.list_tasks(project_id=project.project_id)[0]["task_id"]
    project_store.create_commitment(
        title="Prepare beta checklist",
        task_id=task_id,
        priority="high",
        due_date="2026-03-12",
        project_id=project.project_id,
        owner="alice",
        origin_type="manual",
        origin_ref="test",
    )

    result = runner.invoke(app, ["projects", "brief", project.project_id])
    assert result.exit_code == 0, result.stdout
    assert "Beta" in result.stdout
    assert "Context health:" in result.stdout
    assert "Next Actions" in result.stdout
    assert "Prepare beta checklist" in result.stdout


def test_projects_brief_rejects_unknown_project(test_env) -> None:
    result = runner.invoke(app, ["projects", "brief", "proj_missing"])
    assert result.exit_code == 1
    assert "Project not found" in result.stdout
