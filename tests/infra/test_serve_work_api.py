"""Coverage for sb serve work cockpit API surface."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from brain.decisions.catalog import DecisionCatalog
from brain.decisions.record import RuntimeDecisionRecord
from brain.decisions.store import RuntimeDecisionStore
from brain.projects.store import ProjectStore
from brain.serve import create_serve_app
from brain.tasks.store import AgentTask, AgentTaskStore

pytestmark = [pytest.mark.integration]


def _auth_headers() -> dict[str, str]:
    return {"Authorization": "Bearer test-token"}


def _actor_headers(actor_id: str) -> dict[str, str]:
    return {**_auth_headers(), "X-SB-Person-ID": actor_id}


def _app_db_path(app) -> Path:
    return app.state.settings.paths.db_path


def test_work_summary_requires_auth_and_returns_operator_contract(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    store = ProjectStore(_app_db_path(app))
    project = store.create_project("Alpha", priority="high")
    store.create_task("Capture parking lot", project_id=project.project_id, priority="low")
    doing = store.create_task("Draft launch checklist", project_id=project.project_id)
    store.update_task(doing.task_id, status="in_progress")
    done = store.create_task("Close old checklist", project_id=project.project_id)
    store.update_task(done.task_id, status="done")
    store.create_task("Prepare launch checklist", project_id=project.project_id, priority="high")
    store.create_commitment("Send launch reminder", project_id=project.project_id)
    AgentTaskStore(_app_db_path(app)).create(
        AgentTask(
            title="Unblock release notes",
            status="blocked",
            blockers=["approval"],
            metadata={"project_id": project.project_id},
        )
    )

    unauthorized = client.get("/work/summary")
    assert unauthorized.status_code == 401

    response = client.get("/work/summary", headers=_auth_headers())
    plan_response = client.get("/work/plan", headers=_auth_headers())

    assert response.status_code == 200
    assert plan_response.status_code == 200
    payload = response.json()
    assert "operator_context" in payload
    assert "work_graph" in payload
    assert "work_plan" in payload
    assert "recommended_actions" in payload
    assert isinstance(payload["top_items"], list)
    lanes = {row["id"]: row for row in payload["work_plan"]["lanes"]}
    assert lanes["backlog"]["count"] >= 1
    assert lanes["todo"]["count"] >= 1
    assert lanes["doing"]["count"] >= 1
    assert lanes["blocked"]["count"] >= 1
    assert lanes["done"]["count"] >= 1
    assert payload["work_plan"]["projects"][0]["project_id"] == project.project_id
    assert payload["work_plan"]["projects"][0]["health"] == "blocked"


def test_projects_list_and_detail_expose_tasks_commitments_and_decisions(test_env) -> None:
    vault = Path(test_env["vault"])
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    store = ProjectStore(_app_db_path(app))
    project = store.create_project(
        "Alpha",
        description="Launch readiness",
        priority="high",
        instructions="Use launch-owner language.",
    )
    source = vault / "alpha-brief.md"
    source.write_text("Launch owner context.", encoding="utf-8")
    store.add_knowledge_source(project.project_id, str(source), title="Alpha brief")
    store.add_member(project.project_id, "alice@example.com", display_name="Alice", role="can_edit")
    store.link_session(project.project_id, "chat_alpha", title="Alpha session")
    store.add_milestone(project.project_id, "Customer pilot", due_date="2026-05-01")
    store.create_task("Prepare launch checklist", project_id=project.project_id, priority="high")
    store.create_commitment("Send launch reminder", project_id=project.project_id)
    note = vault / "alpha-decisions.md"
    note.write_text(
        "**DECISION**: Keep launch read-only first\nRationale: Lower rollout risk.\n",
        encoding="utf-8",
    )
    DecisionCatalog(_app_db_path(app)).extract_from_markdown(note, project="Alpha")

    listing = client.get("/projects", headers=_auth_headers())
    detail = client.get(f"/projects/{project.project_id}", headers=_auth_headers())
    context = client.get(f"/projects/{project.project_id}/context", headers=_auth_headers())
    context_audit = client.get(
        f"/projects/{project.project_id}/context-audit",
        headers=_auth_headers(),
    )
    patched = client.patch(
        f"/projects/{project.project_id}",
        json={"visibility": "shared", "knowledge_mode": "retrieval"},
        headers=_auth_headers(),
    )
    missing = client.get("/projects/proj_missing", headers=_auth_headers())

    assert listing.status_code == 200
    assert listing.json()["projects"][0]["project_id"] == project.project_id
    assert listing.json()["projects"][0]["open_task_count"] == 1
    assert listing.json()["projects"][0]["knowledge_source_count"] == 1
    assert detail.status_code == 200
    payload = detail.json()
    assert payload["project"]["name"] == "Alpha"
    assert payload["project"]["instructions"] == "Use launch-owner language."
    assert payload["knowledge_sources"][0]["title"] == "Alpha brief"
    assert payload["members"][0]["member_id"] == "alice@example.com"
    assert payload["recent_sessions"][0]["session_id"] == "chat_alpha"
    assert payload["project"]["milestones"][0]["title"] == "Customer pilot"
    assert payload["tasks"][0]["source"] == "scheduled"
    assert payload["commitments"][0]["title"] == "Send launch reminder"
    assert payload["decisions"][0]["source"] == "catalog"
    assert payload["workspace"]["context_health_status"] == payload["context_health"]["status"]
    assert isinstance(payload["workspace"]["context_health_score"], float)
    assert {row["layer"] for row in payload["context_health"]["layers"]} >= {
        "global_profile",
        "project_instructions",
        "project_knowledge",
    }
    assert context.status_code == 200
    assert "Launch owner context." in context.json()["context_text"]
    assert context_audit.status_code == 200
    assert context_audit.json()["project"]["project_id"] == project.project_id
    assert context_audit.json()["score"] == payload["context_health"]["score"]
    assert patched.status_code == 200
    assert patched.json()["project"]["visibility"] == "shared"
    assert patched.json()["project"]["knowledge_mode"] == "retrieval"
    assert missing.status_code == 404


def test_project_access_roles_gate_shared_workspace_actions(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    store = ProjectStore(_app_db_path(app))
    project = store.create_project("Shared Alpha", visibility="shared")
    store.add_member(project.project_id, "alice@example.com", role="can_use")
    store.add_member(project.project_id, "editor@example.com", role="can_edit")

    alice_detail = client.get(
        f"/projects/{project.project_id}",
        headers=_actor_headers("alice@example.com"),
    )
    alice_patch = client.patch(
        f"/projects/{project.project_id}",
        json={"instructions": "Only editors can set this."},
        headers=_actor_headers("alice@example.com"),
    )
    editor_patch = client.patch(
        f"/projects/{project.project_id}",
        json={"instructions": "Editor-set instructions."},
        headers=_actor_headers("editor@example.com"),
    )
    outsider_detail = client.get(
        f"/projects/{project.project_id}",
        headers=_actor_headers("bob@example.com"),
    )
    outsider_listing = client.get("/projects", headers=_actor_headers("bob@example.com"))

    assert alice_detail.status_code == 200
    assert alice_patch.status_code == 403
    assert editor_patch.status_code == 200
    assert editor_patch.json()["project"]["instructions"] == "Editor-set instructions."
    assert outsider_detail.status_code == 403
    assert outsider_listing.status_code == 200
    assert outsider_listing.json()["projects"] == []


def test_tasks_normalize_scheduled_and_agent_tasks_and_patch_supported_fields(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    project_store = ProjectStore(_app_db_path(app))
    project = project_store.create_project("Alpha")
    scheduled = project_store.create_task(
        "Prepare launch checklist",
        project_id=project.project_id,
        priority="high",
    )
    agent_store = AgentTaskStore(_app_db_path(app))
    agent = agent_store.create(
        AgentTask(
            title="Review generated report",
            description="Agent follow-up",
            priority="medium",
            metadata={"project_id": project.project_id},
        )
    )

    listing = client.get("/tasks", headers=_auth_headers())
    scheduled_patch = client.patch(
        f"/tasks/scheduled:{scheduled.task_id}",
        json={"status": "done"},
        headers=_auth_headers(),
    )
    agent_patch = client.patch(
        f"/tasks/agent:{agent.task_id}",
        json={"status": "in_progress", "priority": "high", "title": "Review report"},
        headers=_auth_headers(),
    )
    unsupported = client.patch(
        f"/tasks/scheduled:{scheduled.task_id}",
        json={"title": "Rename scheduled"},
        headers=_auth_headers(),
    )
    missing = client.get("/tasks/scheduled:task_missing", headers=_auth_headers())

    assert listing.status_code == 200
    rows = listing.json()["tasks"]
    assert {row["source"] for row in rows} >= {"scheduled", "agent"}
    assert scheduled_patch.status_code == 200
    assert scheduled_patch.json()["task"]["status"] == "done"
    assert agent_patch.status_code == 200
    assert agent_patch.json()["task"]["title"] == "Review report"
    assert agent_patch.json()["task"]["priority"] == "high"
    assert unsupported.status_code == 400
    assert missing.status_code == 404


def test_decisions_list_and_detail_normalize_runtime_and_catalog_records(test_env) -> None:
    vault = Path(test_env["vault"])
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    runtime_record = RuntimeDecisionRecord(
        decision_key="launch.scope",
        rationale={"why": "Keep the first rollout small."},
        confidence=0.82,
        tags=["launch"],
        lineage={"trace_id": "trace_launch"},
    )
    RuntimeDecisionStore(_app_db_path(app)).emit(runtime_record)
    note = vault / "decision-catalog.md"
    note.write_text(
        "**DECISION**: Use SQLite-backed work API\nRationale: Reuse local state.\n",
        encoding="utf-8",
    )
    catalog_record = DecisionCatalog(_app_db_path(app)).extract_from_markdown(
        note, project="Alpha"
    )[0]

    listing = client.get("/decisions", headers=_auth_headers())
    runtime_detail = client.get(
        f"/decisions/runtime:{runtime_record.record_id}",
        headers=_auth_headers(),
    )
    catalog_detail = client.get(
        f"/decisions/catalog:{catalog_record.decision_id}",
        headers=_auth_headers(),
    )
    missing = client.get("/decisions/runtime:dr_missing", headers=_auth_headers())

    assert listing.status_code == 200
    rows = listing.json()["decisions"]
    assert {row["source"] for row in rows} >= {"runtime", "catalog"}
    assert runtime_detail.status_code == 200
    assert runtime_detail.json()["decision"]["trace_id"] == "trace_launch"
    assert runtime_detail.json()["decision"]["confidence"] == 0.82
    assert catalog_detail.status_code == 200
    assert catalog_detail.json()["decision"]["project"] == "Alpha"
    assert missing.status_code == 404
