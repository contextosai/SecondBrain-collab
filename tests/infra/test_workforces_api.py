from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from brain.projects.store import ProjectStore
from brain.serve import create_serve_app
from brain.workforce import WorkforceStore

pytestmark = [pytest.mark.integration]


def _auth_headers() -> dict[str, str]:
    return {"Authorization": "Bearer test-token"}


def _review_spec(workforce_id: str = "api_review_team") -> dict:
    return {
        "id": workforce_id,
        "version": "1.0.0",
        "title": "API Review Team",
        "description": "Review local project work.",
        "tags": ["local", "review"],
        "project_selector": {"active": True, "limit": 5},
        "provider_policy": {"primary": "local", "fallbacks": []},
        "roles": [
            {
                "id": "reviewer",
                "goal": "Review selected projects and propose safe next actions.",
                "skills": ["workflow/open-loops"],
                "toolsets": ["projects", "workflow"],
                "engine": "native",
                "runner_kind": "chat",
                "provider": "local",
                "permission_mode": "ask",
                "approval_mode": "ask",
                "write_capable": False,
                "runtime_budget_minutes": 10,
            }
        ],
    }


def test_workforces_api_requires_auth_and_runs_dry_run(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    project = ProjectStore(app.state.settings.paths.db_path).create_project("Alpha")

    unauthorized = client.get("/workforces")
    listed = client.get("/workforces", headers=_auth_headers())
    detail = client.get("/workforces/portfolio_scouts", headers=_auth_headers())
    run = client.post(
        "/workforces/portfolio_scouts/run",
        json={"project_ids": [project.project_id], "dry_run": True, "detach": False},
        headers=_auth_headers(),
    )
    continued = client.post(
        f"/workforces/runs/{run.json()['run']['run_id']}/continue",
        headers=_auth_headers(),
    )
    dashboard = client.get("/workforces/dashboard", headers=_auth_headers())
    lessons = client.get("/workforces/lessons", headers=_auth_headers())

    assert unauthorized.status_code == 401
    assert listed.status_code == 200
    assert any(row["id"] == "portfolio_scouts" for row in listed.json()["workforces"])
    assert detail.status_code == 200
    assert detail.json()["workforce"]["title"] == "Portfolio Scouts"
    assert run.status_code == 200
    assert run.json()["run"]["status"] == "dry_run"
    assert continued.status_code == 200
    assert continued.json()["run"]["status"] == "dry_run"
    assert dashboard.status_code == 200
    assert "summary" in dashboard.json()
    assert lessons.status_code == 200
    assert "lessons" in lessons.json()


def test_workforces_api_continues_completed_run(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    run = WorkforceStore(app.state.settings.paths.db_path).create_run(
        workforce_id="portfolio_scouts",
        workforce_version="1.0.0",
        title="Portfolio Scouts",
        selected_project_ids=[],
        status="completed",
        metadata={},
    )

    response = client.post(
        f"/workforces/runs/{run['run_id']}/continue",
        headers=_auth_headers(),
    )

    assert response.status_code == 200
    assert response.json()["run"]["run_id"] == run["run_id"]
    assert response.json()["run"]["status"] == "completed"


def test_workforces_api_deploy_and_promote_lesson(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    deployed = client.post("/workforces/portfolio_scouts/deploy", headers=_auth_headers())
    run = client.post(
        "/workforces/portfolio_scouts/run",
        json={"dry_run": False, "detach": False},
        headers=_auth_headers(),
    )
    lessons = client.get("/workforces/lessons", headers=_auth_headers()).json()["lessons"]
    proposals = client.get("/workforces/proposals", headers=_auth_headers()).json()["proposals"]
    assert deployed.status_code == 200
    assert run.status_code == 200
    assert run.json()["run"]["status"] == "completed"
    assert lessons
    assert proposals
    promoted = client.post(
        f"/workforces/lessons/{lessons[0]['lesson_id']}/promote",
        headers=_auth_headers(),
    )
    reviewed = client.post(
        f"/workforces/proposals/{proposals[0]['proposal_id']}/review",
        headers=_auth_headers(),
    )
    rejected = client.post(
        f"/workforces/proposals/{proposals[0]['proposal_id']}/reject",
        headers=_auth_headers(),
    )
    assert promoted.status_code == 200
    assert promoted.json()["lesson"]["status"] == "promoted"
    assert reviewed.status_code == 200
    assert reviewed.json()["proposal"]["status"] == "reviewed"
    assert rejected.status_code == 200
    assert rejected.json()["proposal"]["status"] == "rejected"


def test_workforces_api_authoring_endpoints_require_auth_and_create_overlay(
    test_env, monkeypatch
) -> None:
    monkeypatch.setenv("HOME", str(test_env["temp_dir"]))
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    unauthorized = client.get("/workforces/capabilities")
    capabilities = client.get("/workforces/capabilities", headers=_auth_headers())
    templates = client.get("/workforces/templates", headers=_auth_headers())
    validated = client.post(
        "/workforces/validate",
        json={"spec": _review_spec()},
        headers=_auth_headers(),
    )
    created = client.post(
        "/workforces",
        json={"spec": _review_spec()},
        headers=_auth_headers(),
    )
    listed = client.get("/workforces?include_disabled=true", headers=_auth_headers())

    assert unauthorized.status_code == 401
    assert capabilities.status_code == 200
    assert "workflow/open-loops" in {row["ref"] for row in capabilities.json()["workflow_skills"]}
    assert templates.status_code == 200
    assert any(row["template_id"] == "blank_review_team" for row in templates.json()["templates"])
    assert validated.status_code == 200
    assert validated.json()["valid"] is True
    assert created.status_code == 200
    assert created.json()["created"] is True
    assert created.json()["workforce"]["source_type"] == "local_overlay"
    row = next(row for row in listed.json()["workforces"] if row["id"] == "api_review_team")
    assert row["source_type"] == "local_overlay"
    assert row["enabled"] is True

    disabled = client.post("/workforces/api_review_team/disable", headers=_auth_headers())
    enabled = client.post("/workforces/api_review_team/enable", headers=_auth_headers())
    assert disabled.status_code == 200
    assert disabled.json()["enabled"] is False
    assert enabled.status_code == 200
    assert enabled.json()["enabled"] is True

    updated_payload = _review_spec()
    updated_payload["description"] = "Updated review team."
    updated = client.put(
        "/workforces/api_review_team",
        json={"spec": updated_payload},
        headers=_auth_headers(),
    )
    assert updated.status_code == 200
    assert updated.json()["updated"] is True


def test_workforces_api_rejects_builtin_update(test_env, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(test_env["temp_dir"]))
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    response = client.put(
        "/workforces/portfolio_scouts",
        json={"spec": _review_spec("portfolio_scouts")},
        headers=_auth_headers(),
    )

    assert response.status_code == 400
    assert "built-in workforces are read-only" in str(response.json()["detail"])
