"""CLI tests for local skill-pack discovery."""

from __future__ import annotations
import pytest

import json

from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _load_json(stdout: str) -> dict:
    return json.loads(stdout.strip())


def test_skills_list_discovers_skill_md_and_yaml(test_env):
    temp_dir = test_env["temp_dir"]
    skills_root = temp_dir / "skills"
    skill_dir = skills_root / "weather"
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        "# Weather Skill\nSummarize weather forecasts.\n", encoding="utf-8"
    )
    (skill_dir / "skill.yaml").write_text(
        "name: weather\n"
        "description: Weather summary skill\n"
        "tools:\n"
        "  - fetch_weather\n"
        "  - summarize\n",
        encoding="utf-8",
    )

    result = runner.invoke(app, ["skills", "list", "--path", str(skills_root), "--json"])
    assert result.exit_code == 0
    payload = _load_json(result.stdout)
    assert payload["count"] == 1
    skill = payload["skills"][0]
    assert skill["name"] == "weather"
    assert skill["has_skill_md"] is True
    assert skill["has_skill_yaml"] is True
    assert skill["valid"] is True
    assert "fetch_weather" in skill["tools"]


def test_skills_list_marks_invalid_yaml(test_env):
    temp_dir = test_env["temp_dir"]
    skills_root = temp_dir / "skills"
    skill_dir = skills_root / "broken"
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "skill.yaml").write_text("name: broken\ntools: [a, b\n", encoding="utf-8")

    result = runner.invoke(app, ["skills", "list", "--path", str(skills_root), "--json"])
    assert result.exit_code == 0
    payload = _load_json(result.stdout)
    assert payload["count"] == 1
    skill = payload["skills"][0]
    assert skill["valid"] is False
    assert len(skill["errors"]) > 0


def test_skills_list_can_include_codex_home(monkeypatch, test_env):
    temp_dir = test_env["temp_dir"]
    codex_home = temp_dir / "codex_home"
    skills_root = codex_home / "skills"
    skill_dir = skills_root / "calendar"
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        "# Calendar Skill\nManage calendar tasks.\n", encoding="utf-8"
    )
    monkeypatch.setenv("CODEX_HOME", str(codex_home))

    result = runner.invoke(
        app,
        [
            "skills",
            "list",
            "--path",
            str(temp_dir / "workspace_skills_missing"),
            "--include-codex-home",
            "--json",
        ],
    )
    assert result.exit_code == 0
    payload = _load_json(result.stdout)
    names = {skill["name"] for skill in payload["skills"]}
    assert "Calendar Skill" in names or "calendar" in names
