"""Serve API coverage for versioned content editing."""

from __future__ import annotations

import base64
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from brain.serve import create_serve_app
from brain.serve.routers import content as content_router

pytestmark = [pytest.mark.integration]


def _auth_headers() -> dict[str, str]:
    return {"Authorization": "Bearer test-token"}


def _run_git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, text=True, capture_output=True)


def _artifact_id(rel_path: str) -> str:
    return base64.urlsafe_b64encode(rel_path.encode("utf-8")).decode("ascii").rstrip("=")


def _write_demo_repo(root: Path) -> Path:
    repo = root / "repo"
    (repo / "skills" / "demo-skill").mkdir(parents=True)
    (repo / "brain" / "prompts" / "specs" / "demo").mkdir(parents=True)
    (repo / "templates" / "agent").mkdir(parents=True)
    (repo / "docs").mkdir(parents=True)

    (repo / "skills" / "demo-skill" / "SKILL.md").write_text(
        "\n".join(
            [
                "---",
                "name: demo-skill",
                'description: "Use when editing demo content."',
                'version: "1.0.0"',
                "triggers:",
                '  - "edit demo skill"',
                '  - "update demo skill"',
                "required_tools: []",
                "examples: []",
                "tests: []",
                "performance: {}",
                "---",
                "# Demo Skill",
                "",
                "Follow the demo workflow.",
                "",
            ]
        ),
        encoding="utf-8",
    )
    (repo / "brain" / "prompts" / "specs" / "demo" / "demo.prompt.v1.yaml").write_text(
        "\n".join(
            [
                "id: demo.prompt",
                'version: "1.0.0"',
                "status: active",
                "kind: text",
                "engine: minimal",
                "variables:",
                "  - name: topic",
                'text: "Write about {{ topic }}."',
                "",
            ]
        ),
        encoding="utf-8",
    )
    (repo / "templates" / "agent" / "SOUL.md").write_text("# Agent Soul\n", encoding="utf-8")
    (repo / "docs" / "secret.md").write_text("# Not editable here\n", encoding="utf-8")

    outside = root / "outside.md"
    outside.write_text("# Outside\n", encoding="utf-8")
    (repo / "skills" / "escape").mkdir(parents=True)
    (repo / "skills" / "escape" / "SKILL.md").symlink_to(outside)

    _run_git(repo, "init", "-q")
    _run_git(repo, "add", ".")
    _run_git(
        repo,
        "-c",
        "user.name=Test User",
        "-c",
        "user.email=test@example.com",
        "commit",
        "-m",
        "Initial content",
        "-q",
    )
    return repo


def _client_for_repo(test_env, monkeypatch) -> tuple[TestClient, Path]:
    repo = _write_demo_repo(test_env["temp_dir"])
    monkeypatch.setattr(content_router, "get_repo_root", lambda: repo)
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    return TestClient(app), repo


def test_content_routes_require_auth_and_list_allowlisted_artifacts(test_env, monkeypatch) -> None:
    client, _repo = _client_for_repo(test_env, monkeypatch)

    unauthorized = client.get("/content/artifacts")
    assert unauthorized.status_code == 401

    response = client.get("/content/artifacts", headers=_auth_headers())
    assert response.status_code == 200
    paths = {row["path"] for row in response.json()["artifacts"]}

    assert "skills/demo-skill/SKILL.md" in paths
    assert "brain/prompts/specs/demo/demo.prompt.v1.yaml" in paths
    assert "templates/agent/SOUL.md" in paths
    assert "docs/secret.md" not in paths
    assert "skills/escape/SKILL.md" not in paths


def test_content_save_rejects_stale_hash_invalid_skill_and_invalid_prompt(
    test_env,
    monkeypatch,
) -> None:
    client, repo = _client_for_repo(test_env, monkeypatch)
    skill_id = _artifact_id("skills/demo-skill/SKILL.md")

    detail = client.get(f"/content/artifacts/{skill_id}", headers=_auth_headers()).json()
    stale_base_hash = detail["base_hash"]
    skill_path = repo / "skills" / "demo-skill" / "SKILL.md"
    skill_path.write_text(detail["content"] + "\n<!-- external edit -->\n", encoding="utf-8")

    stale = client.put(
        f"/content/artifacts/{skill_id}",
        headers=_auth_headers(),
        json={"content": detail["content"], "base_hash": stale_base_hash},
    )
    assert stale.status_code == 409
    stale_detail = stale.json()["detail"]
    assert stale_detail["current_hash"] != stale_base_hash
    assert "<!-- external edit -->" in stale_detail["current_content"]

    fresh = client.get(f"/content/artifacts/{skill_id}", headers=_auth_headers()).json()
    invalid_skill = fresh["content"].replace("name: demo-skill", "name: other-name")
    rejected = client.put(
        f"/content/artifacts/{skill_id}",
        headers=_auth_headers(),
        json={"content": invalid_skill, "base_hash": fresh["base_hash"]},
    )
    assert rejected.status_code == 422
    assert "name: demo-skill" in skill_path.read_text(encoding="utf-8")

    prompt_id = _artifact_id("brain/prompts/specs/demo/demo.prompt.v1.yaml")
    prompt = client.get(f"/content/artifacts/{prompt_id}", headers=_auth_headers()).json()
    invalid_prompt = prompt["content"].replace("variables:\n  - name: topic\n", "")
    prompt_rejected = client.put(
        f"/content/artifacts/{prompt_id}",
        headers=_auth_headers(),
        json={"content": invalid_prompt, "base_hash": prompt["base_hash"]},
    )
    assert prompt_rejected.status_code == 422


def test_content_save_diff_history_and_explicit_version(test_env, monkeypatch) -> None:
    client, _repo = _client_for_repo(test_env, monkeypatch)
    skill_id = _artifact_id("skills/demo-skill/SKILL.md")
    detail = client.get(f"/content/artifacts/{skill_id}", headers=_auth_headers()).json()
    edited = detail["content"] + "\n## Notes\n\nKeep this reviewed.\n"

    saved = client.put(
        f"/content/artifacts/{skill_id}",
        headers=_auth_headers(),
        json={"content": edited, "base_hash": detail["base_hash"]},
    )
    assert saved.status_code == 200
    assert saved.json()["base_hash"] != detail["base_hash"]

    diff = client.get(f"/content/artifacts/{skill_id}/diff", headers=_auth_headers())
    assert diff.status_code == 200
    assert "+## Notes" in diff.json()["diff"]

    _run_git(_repo, "add", "skills/demo-skill/SKILL.md")
    staged_diff = client.get(f"/content/artifacts/{skill_id}/diff", headers=_auth_headers())
    assert staged_diff.status_code == 200
    assert "+## Notes" in staged_diff.json()["diff"]

    before_history = client.get(
        f"/content/artifacts/{skill_id}/history",
        headers=_auth_headers(),
    )
    assert before_history.status_code == 200
    assert before_history.json()["history"][0]["subject"] == "Initial content"

    versioned = client.post(
        f"/content/artifacts/{skill_id}/version",
        headers=_auth_headers(),
        json={"message": "Version demo skill"},
    )
    assert versioned.status_code == 200
    assert versioned.json()["committed"] is True
    assert versioned.json()["commit"]["subject"] == "Version demo skill"

    after_diff = client.get(f"/content/artifacts/{skill_id}/diff", headers=_auth_headers())
    assert after_diff.json()["diff"] == ""


def test_content_rejects_invalid_or_unlisted_artifact_ids(test_env, monkeypatch) -> None:
    client, _repo = _client_for_repo(test_env, monkeypatch)

    traversal = client.get(
        f"/content/artifacts/{_artifact_id('../outside.md')}",
        headers=_auth_headers(),
    )
    assert traversal.status_code == 400

    unlisted = client.get(
        f"/content/artifacts/{_artifact_id('docs/secret.md')}",
        headers=_auth_headers(),
    )
    assert unlisted.status_code == 404
