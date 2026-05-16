"""Tests for project management tools and store."""

from __future__ import annotations

import pytest

from brain.projects.models import Project, ScheduledTask
from brain.projects.context_audit import audit_project_context
from brain.projects.store import ProjectStore
from brain.state import run_migrations


@pytest.fixture
def project_store(test_env):
    from brain.config import get_settings

    settings = get_settings()
    run_migrations(settings.paths.db_path)
    return ProjectStore(settings.paths.db_path)


def test_create_project(project_store):
    project = project_store.create_project(
        name="Test Project",
        description="A test",
        priority="high",
    )
    assert project.project_id.startswith("proj_")
    assert project.name == "Test Project"
    assert project.status == "active"
    assert project.priority == "high"


def test_list_projects(project_store):
    project_store.create_project(name="P1")
    project_store.create_project(name="P2")
    rows = project_store.list_projects()
    assert len(rows) >= 2
    names = {r["name"] for r in rows}
    assert "P1" in names
    assert "P2" in names


def test_get_project(project_store):
    created = project_store.create_project(name="Detail Project", goals=["g1", "g2"])
    fetched = project_store.get_project(created.project_id)
    assert fetched is not None
    assert fetched.name == "Detail Project"
    assert fetched.goals == ["g1", "g2"]


def test_update_project(project_store):
    project = project_store.create_project(name="Update Me")
    result = project_store.update_project(project.project_id, status="completed")
    assert result is True
    fetched = project_store.get_project(project.project_id)
    assert fetched.status == "completed"


def test_add_milestone(project_store):
    project = project_store.create_project(name="Milestone Project")
    ms = project_store.add_milestone(project.project_id, "Phase 1", due_date="2025-12-31")
    assert ms.milestone_id.startswith("ms_")
    fetched = project_store.get_project(project.project_id)
    assert len(fetched.milestones) == 1
    assert fetched.milestones[0].title == "Phase 1"


def test_create_and_list_tasks(project_store):
    task = project_store.create_task(title="Do something", priority="high")
    assert task.task_id.startswith("task_")
    rows = project_store.list_tasks()
    assert len(rows) >= 1
    assert any(r["title"] == "Do something" for r in rows)


def test_project_model_to_dict():
    p = Project(name="Test", goals=["a", "b"])
    d = p.to_dict()
    assert d["name"] == "Test"
    assert d["goals"] == ["a", "b"]


def test_scheduled_task_model():
    t = ScheduledTask(title="Review", priority="high", recurrence="weekly")
    assert t.status == "pending"
    assert t.recurrence == "weekly"


def test_project_context_audit_flags_missing_layers(project_store, test_env):
    from brain.config import get_settings

    settings = get_settings()
    project = project_store.create_project(name="Bare Project")

    payload = audit_project_context(settings, project.project_id)

    layers = {row["layer"]: row for row in payload["layers"]}
    assert payload["status"] == "missing"
    assert layers["global_profile"]["status"] == "missing"
    assert layers["project_instructions"]["status"] == "missing"
    assert layers["project_knowledge"]["status"] == "missing"
    assert layers["project_routines"]["status"] == "warn"
    assert payload["recommendations"]


def test_project_context_audit_passes_for_layered_context(project_store, test_env):
    from brain.config import get_settings

    settings = get_settings()
    (settings.paths.vault / "USER.md").write_text(
        """---
name: Ada Lovelace
email: ada@example.com
timezone: UTC
team: Analytical Engines
preferences:
  writing:
    tone: concise
    avoid: hype and vague claims
---
""",
        encoding="utf-8",
    )
    (settings.paths.vault / "_workspace_context.md").write_text(
        "Prefer local-first workflows and cite project evidence.",
        encoding="utf-8",
    )
    source = settings.paths.vault / "alpha-brief.md"
    source.write_text("Alpha launch brief with support constraints.", encoding="utf-8")
    project = project_store.create_project(
        name="Layered Project",
        instructions=(
            "Purpose: ship the alpha. Audience: launch stakeholders. "
            "Tone and voice: concise operator notes. Workflow: weekly review. "
            "Avoid speculative claims."
        ),
    )
    project_store.add_knowledge_source(
        project.project_id,
        str(source),
        title="Alpha brief",
        summary="Launch support constraints",
    )
    project_store.create_task(
        title="Weekly alpha context review",
        project_id=project.project_id,
        recurrence="weekly",
    )

    payload = audit_project_context(settings, project.project_id)

    assert payload["status"] == "ok"
    assert payload["score"] == 1.0
    assert payload["recommendations"] == []
