"""CLI lifecycle tests for sb skills validate/show/add/create/pack."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _write_skill(skill_dir: Path, fm_yaml: str, body: str = "# Body") -> Path:
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\n{fm_yaml}\n---\n{body}",
        encoding="utf-8",
    )
    return skill_dir


def _load_json(stdout: str) -> dict:
    return json.loads(stdout.strip())


class TestSkillsValidate:
    def test_validate_valid_skill(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        _write_skill(
            skills_root / "good-skill",
            'name: good-skill\ndescription: "A good skill."',
        )
        result = runner.invoke(app, ["skills", "validate", "--path", str(skills_root), "--json"])
        assert result.exit_code == 0
        payload = _load_json(result.stdout)
        assert payload["total_errors"] == 0
        assert payload["results"][0]["valid"] is True

    def test_validate_invalid_skill(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        d = skills_root / "BadName"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text("---\nname: BadName\ndescription: bad\n---\n# Body\n")
        result = runner.invoke(app, ["skills", "validate", "--path", str(skills_root), "--json"])
        assert result.exit_code == 1
        payload = _load_json(result.stdout)
        assert payload["total_errors"] > 0

    def test_validate_strict_mode(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        _write_skill(
            skills_root / "no-triggers",
            'name: no-triggers\ndescription: "Just a plain description without triggers."',
        )
        result = runner.invoke(
            app, ["skills", "validate", "--path", str(skills_root), "--strict", "--json"]
        )
        payload = _load_json(result.stdout)
        assert payload["total_warnings"] > 0

    def test_validate_empty_root(self, test_env):
        temp_dir = test_env["temp_dir"]
        empty = temp_dir / "empty_skills"
        empty.mkdir()
        result = runner.invoke(app, ["skills", "validate", "--path", str(empty)])
        assert result.exit_code == 0


class TestSkillsShow:
    def test_show_meta_only(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        _write_skill(
            skills_root / "shown",
            'name: shown\ndescription: "Shown skill."',
            body="# Detailed body",
        )
        result = runner.invoke(
            app, ["skills", "show", "shown", "--path", str(skills_root), "--meta-only", "--json"]
        )
        assert result.exit_code == 0
        payload = _load_json(result.stdout)
        assert payload["name"] == "shown"
        assert "body" not in payload

    def test_show_full(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        skill_dir = _write_skill(
            skills_root / "full-show",
            'name: full-show\ndescription: "Full show skill."',
            body="# Full body here",
        )
        rules_dir = skill_dir / "rules"
        rules_dir.mkdir()
        (rules_dir / "quality.md").write_text("Show this rule.", encoding="utf-8")
        result = runner.invoke(
            app, ["skills", "show", "full-show", "--path", str(skills_root), "--json"]
        )
        assert result.exit_code == 0
        payload = _load_json(result.stdout)
        assert "body" in payload
        assert "Full body here" in payload["body"]
        assert payload["linked_files"] == {"rules/quality.md": "Show this rule."}

    def test_show_not_found(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        skills_root.mkdir(parents=True, exist_ok=True)
        result = runner.invoke(app, ["skills", "show", "nonexistent", "--path", str(skills_root)])
        assert result.exit_code == 1


class TestSkillsCreate:
    def test_create_scaffold(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        result = runner.invoke(
            app,
            ["skills", "create", "new-skill", "--path", str(skills_root), "-d", "Test skill."],
        )
        assert result.exit_code == 0
        skill_dir = skills_root / "new-skill"
        assert skill_dir.is_dir()
        skill_md = skill_dir / "SKILL.md"
        assert skill_md.exists()
        content = skill_md.read_text()
        assert "name: new-skill" in content
        assert (skill_dir / "scripts").is_dir()
        assert (skill_dir / "references").is_dir()
        assert (skill_dir / "rules").is_dir()

    def test_create_invalid_name(self, test_env):
        temp_dir = test_env["temp_dir"]
        result = runner.invoke(
            app, ["skills", "create", "BadName", "--path", str(temp_dir / "skills")]
        )
        assert result.exit_code == 1

    def test_create_already_exists(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        _write_skill(skills_root / "exists", 'name: exists\ndescription: "Exists."')
        result = runner.invoke(app, ["skills", "create", "exists", "--path", str(skills_root)])
        assert result.exit_code == 1


class TestSkillsAdd:
    def test_add_from_folder(self, test_env):
        temp_dir = test_env["temp_dir"]
        source = _write_skill(
            temp_dir / "source" / "imported",
            'name: imported\ndescription: "Imported skill."',
        )
        target = temp_dir / "target_skills"
        result = runner.invoke(app, ["skills", "add", str(source), "--path", str(target)])
        assert result.exit_code == 0
        assert (target / "imported" / "SKILL.md").exists()

    def test_add_from_zip(self, test_env):
        temp_dir = test_env["temp_dir"]
        source = _write_skill(
            temp_dir / "zip_source" / "zipped",
            'name: zipped\ndescription: "Zipped skill."',
        )
        zip_path = temp_dir / "zipped.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            for f in source.rglob("*"):
                if f.is_file():
                    zf.write(f, str(f.relative_to(source.parent)))

        target = temp_dir / "target_skills2"
        result = runner.invoke(app, ["skills", "add", str(zip_path), "--path", str(target)])
        assert result.exit_code == 0
        assert (target / "zipped" / "SKILL.md").exists()

    def test_add_invalid_validation(self, test_env):
        temp_dir = test_env["temp_dir"]
        bad = temp_dir / "bad_source" / "BadSkill"
        bad.mkdir(parents=True)
        (bad / "SKILL.md").write_text("---\nname: BadSkill\ndescription: bad\n---\n")
        result = runner.invoke(app, ["skills", "add", str(bad), "--path", str(temp_dir / "tgt")])
        assert result.exit_code == 1


class TestSkillsPack:
    def test_pack_creates_zip(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        _write_skill(
            skills_root / "packable",
            'name: packable\ndescription: "Packable skill."',
        )
        out = temp_dir / "packable.zip"
        result = runner.invoke(
            app, ["skills", "pack", "packable", "--path", str(skills_root), "-o", str(out)]
        )
        assert result.exit_code == 0
        assert out.exists()
        with zipfile.ZipFile(out, "r") as zf:
            names = zf.namelist()
            assert any("SKILL.md" in n for n in names)

    def test_pack_not_found(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        skills_root.mkdir(parents=True, exist_ok=True)
        result = runner.invoke(app, ["skills", "pack", "nonexistent", "--path", str(skills_root)])
        assert result.exit_code == 1
