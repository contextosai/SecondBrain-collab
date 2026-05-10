from __future__ import annotations
import pytest

import json
from pathlib import Path

import yaml

from typer.testing import CliRunner

from brain.cli import app
from brain.projects.store import ProjectStore
from brain.config import get_settings
from brain.state import run_migrations
from brain.workforce import WorkforceStore

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _payload(stdout: str) -> dict:
    data = json.loads(stdout.strip())
    assert isinstance(data, dict)
    return data


def _review_spec(workforce_id: str = "cli_review_team") -> dict:
    return {
        "id": workforce_id,
        "version": "1.0.0",
        "title": "CLI Review Team",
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


def test_workforce_cli_list_show_lint_deploy_dashboard(test_env) -> None:
    _ = test_env
    listed = runner.invoke(app, ["workforce", "list", "--json"])
    assert listed.exit_code == 0, listed.stdout
    listed_payload = _payload(listed.stdout)
    assert any(row["id"] == "portfolio_scouts" for row in listed_payload["workforces"])
    assert any(row["id"] == "daily_operator_briefing" for row in listed_payload["workforces"])

    shown = runner.invoke(app, ["workforce", "show", "portfolio_scouts", "--json"])
    assert shown.exit_code == 0, shown.stdout
    shown_payload = _payload(shown.stdout)
    assert shown_payload["title"] == "Portfolio Scouts"
    assert len(shown_payload["roles"]) == 4

    linted = runner.invoke(app, ["workforce", "lint", "--json"])
    assert linted.exit_code == 0, linted.stdout
    lint_payload = json.loads(linted.stdout)
    assert any(row["workforce_id"] == "portfolio_scouts" for row in lint_payload)

    deployed = runner.invoke(app, ["workforce", "deploy", "portfolio_scouts", "--json"])
    assert deployed.exit_code == 0, deployed.stdout
    deployed_payload = _payload(deployed.stdout)
    assert deployed_payload["automation"]["metadata"]["workforce_id"] == "portfolio_scouts"

    dashboard = runner.invoke(app, ["workforce", "dashboard", "--json"])
    assert dashboard.exit_code == 0, dashboard.stdout
    dashboard_payload = _payload(dashboard.stdout)
    assert "summary" in dashboard_payload
    assert "proposal_count" in dashboard_payload["summary"]


def test_workforce_cli_run_dry_run_for_project(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    project = ProjectStore(settings.paths.db_path).create_project("Alpha")

    result = runner.invoke(
        app,
        [
            "workforce",
            "run",
            "portfolio_scouts",
            "--project",
            project.project_id,
            "--dry-run",
            "--no-detach",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.stdout
    payload = _payload(result.stdout)
    assert payload["status"] == "dry_run"
    assert payload["selected_project_ids"] == [project.project_id]
    assert len(payload["role_previews"]) == 4
    assert payload["role_previews"][0]["session_request"]["tool_sets"]
    assert "Role SOPs:" in payload["role_previews"][0]["session_request"]["goal"]


def test_workforce_cli_continue_completed_run(test_env) -> None:
    _ = test_env
    settings = get_settings()
    store = WorkforceStore(settings.paths.db_path)
    run = store.create_run(
        workforce_id="portfolio_scouts",
        workforce_version="1.0.0",
        title="Portfolio Scouts",
        selected_project_ids=[],
        status="completed",
        metadata={},
    )

    result = runner.invoke(app, ["workforce", "continue", run["run_id"], "--json"])

    assert result.exit_code == 0, result.stdout
    payload = _payload(result.stdout)
    assert payload["run_id"] == run["run_id"]
    assert payload["status"] == "completed"


def test_workforce_cli_proposal_lifecycle(test_env) -> None:
    _ = test_env
    run_result = runner.invoke(
        app,
        ["workforce", "run", "portfolio_scouts", "--no-detach", "--json"],
    )
    assert run_result.exit_code == 0, run_result.stdout

    listed = runner.invoke(
        app,
        ["workforce", "proposals", "list", "--workforce", "portfolio_scouts", "--json"],
    )
    assert listed.exit_code == 0, listed.stdout
    proposals = _payload(listed.stdout)["proposals"]
    assert proposals
    proposal_id = proposals[0]["proposal_id"]

    reviewed = runner.invoke(app, ["workforce", "proposals", "review", proposal_id, "--json"])
    assert reviewed.exit_code == 0, reviewed.stdout
    assert _payload(reviewed.stdout)["status"] == "reviewed"

    rejected = runner.invoke(app, ["workforce", "proposals", "reject", proposal_id, "--json"])
    assert rejected.exit_code == 0, rejected.stdout
    assert _payload(rejected.stdout)["status"] == "rejected"


def test_workforce_cli_authoring_commands(test_env, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(test_env["temp_dir"]))
    spec_path = Path(test_env["temp_dir"]) / "cli_review_team.yaml"
    spec_path.write_text(yaml.safe_dump(_review_spec(), sort_keys=False), encoding="utf-8")

    capabilities = runner.invoke(app, ["workforce", "capabilities", "--json"])
    templates = runner.invoke(app, ["workforce", "templates", "--json"])
    validated = runner.invoke(
        app,
        ["workforce", "validate", "--file", str(spec_path), "--json"],
    )
    created = runner.invoke(
        app,
        ["workforce", "create", "--file", str(spec_path), "--json"],
    )
    disabled = runner.invoke(app, ["workforce", "disable", "cli_review_team", "--json"])
    enabled = runner.invoke(app, ["workforce", "enable", "cli_review_team", "--json"])

    assert capabilities.exit_code == 0, capabilities.stdout
    assert "projects" in _payload(capabilities.stdout)["toolsets"]
    assert templates.exit_code == 0, templates.stdout
    assert any(
        row["template_id"] == "blank_review_team" for row in _payload(templates.stdout)["templates"]
    )
    assert validated.exit_code == 0, validated.stdout
    assert _payload(validated.stdout)["valid"] is True
    assert created.exit_code == 0, created.stdout
    assert _payload(created.stdout)["created"] is True
    assert disabled.exit_code == 0, disabled.stdout
    assert _payload(disabled.stdout)["enabled"] is False
    assert enabled.exit_code == 0, enabled.stdout
    assert _payload(enabled.stdout)["enabled"] is True
