from __future__ import annotations

from pathlib import Path

import pytest

from brain.config import get_settings
from brain.state import run_migrations
from brain.workforce import WorkforceAuthoringService, WorkforceRegistry


def _review_spec(workforce_id: str = "my_review_team") -> dict:
    return {
        "id": workforce_id,
        "version": "1.0.0",
        "title": "My Review Team",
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


def _service(tmp_path: Path, test_env) -> WorkforceAuthoringService:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    overlay = tmp_path / "workforces"
    registry = WorkforceRegistry(
        settings=settings,
        workforce_overlay_paths=[str(overlay)],
        db_path=settings.paths.db_path,
    )
    return WorkforceAuthoringService(settings=settings, registry=registry, overlay_dir=overlay)


def test_authoring_service_writes_only_inside_overlay(tmp_path: Path, test_env) -> None:
    service = _service(tmp_path, test_env)

    path = service.overlay_path_for_id("my_review_team")

    assert path == (tmp_path / "workforces" / "my_review_team.yaml").resolve()
    with pytest.raises(ValueError, match="escaped overlay"):
        service.overlay_path_for_id("../escape")


def test_authoring_service_rejects_unsafe_review_first_spec(tmp_path: Path, test_env) -> None:
    service = _service(tmp_path, test_env)
    payload = _review_spec()
    payload["provider_policy"] = {"primary": "openai", "fallbacks": []}
    payload["roles"][0]["write_capable"] = True
    payload["roles"][0]["engine"] = "codex"
    payload["roles"][0]["runner_kind"] = "bridge"

    result = service.validate_payload(payload)

    assert result["valid"] is False
    assert "provider_policy.primary must be local for UI-authored workforces" in result["errors"]
    assert "role reviewer: write_capable must be false" in result["errors"]
    assert "role reviewer: engine must be native" in result["errors"]
    assert "role reviewer: runner_kind must not be bridge" in result["errors"]


def test_authoring_service_reports_missing_skill_and_toolset(tmp_path: Path, test_env) -> None:
    service = _service(tmp_path, test_env)
    payload = _review_spec()
    payload["roles"][0]["skills"] = ["workflow/nope"]
    payload["roles"][0]["toolsets"] = ["imaginary"]

    result = service.validate_payload(payload)

    assert result["valid"] is False
    assert "unknown workforce skill reference: workflow/nope" in result["errors"]
    assert "unknown workforce toolset: imaginary" in result["errors"]


def test_authoring_service_creates_overlay_and_registry_sees_it(tmp_path: Path, test_env) -> None:
    service = _service(tmp_path, test_env)

    created = service.create(_review_spec("overlay_review_team"))
    row = service.registry.get_workforce("overlay_review_team", include_disabled=True)

    assert created["created"] is True
    assert created["path"].endswith("overlay_review_team.yaml")
    assert row is not None
    assert row.spec.title == "My Review Team"
    assert service.source_type(row.source_path) == "local_overlay"


def test_authoring_service_overlay_override_is_explicit(tmp_path: Path, test_env) -> None:
    service = _service(tmp_path, test_env)
    built_in = service.registry.get_workforce("portfolio_scouts", include_disabled=True)
    assert built_in is not None

    collision = service.create(_review_spec("portfolio_scouts"))

    assert collision["created"] is False
    assert collision["valid"] is False
    assert collision["errors"] == ["workforce id already exists: portfolio_scouts"]
