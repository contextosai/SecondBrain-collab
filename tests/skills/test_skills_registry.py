"""Tests for brain.skills.registry in-memory cache and SQLite persistence."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path


from brain.skills.registry import SkillRegistry


def _write_skill(skill_dir: Path, fm_yaml: str, body: str = "# Body") -> Path:
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\n{fm_yaml}\n---\n{body}",
        encoding="utf-8",
    )
    return skill_dir


class TestSkillRegistryInMemory:
    def test_refresh_discovers_skills(self, tmp_path):
        _write_skill(tmp_path / "alpha", 'name: alpha\ndescription: "Alpha."')
        _write_skill(tmp_path / "beta", 'name: beta\ndescription: "Beta."')
        registry = SkillRegistry()
        manifests = registry.refresh([tmp_path])
        assert len(manifests) == 2
        assert set(registry.names()) == {"alpha", "beta"}

    def test_get(self, tmp_path):
        _write_skill(tmp_path / "one", 'name: one\ndescription: "One."')
        registry = SkillRegistry()
        registry.refresh([tmp_path])
        assert registry.get("one") is not None
        assert registry.get("nonexistent") is None

    def test_all_manifests(self, tmp_path):
        _write_skill(tmp_path / "a", 'name: a\ndescription: "A."')
        registry = SkillRegistry()
        registry.refresh([tmp_path])
        assert len(registry.all_manifests()) == 1

    def test_is_stale_false_when_unchanged(self, tmp_path):
        _write_skill(tmp_path / "stable", 'name: stable\ndescription: "Stable."')
        registry = SkillRegistry()
        registry.refresh([tmp_path])
        m = registry.get("stable")
        assert m is not None
        assert not registry.is_stale(m)

    def test_is_stale_true_when_deleted(self, tmp_path):
        skill_dir = _write_skill(tmp_path / "gone", 'name: gone\ndescription: "Gone."')
        registry = SkillRegistry()
        registry.refresh([tmp_path])
        m = registry.get("gone")
        assert m is not None
        (skill_dir / "SKILL.md").unlink()
        assert registry.is_stale(m)

    def test_is_stale_true_when_rule_file_changes(self, tmp_path):
        skill_dir = _write_skill(tmp_path / "ruled", 'name: ruled\ndescription: "Ruled."')
        rules_dir = skill_dir / "rules"
        rules_dir.mkdir()
        rule_file = rules_dir / "quality.md"
        rule_file.write_text("First", encoding="utf-8")

        registry = SkillRegistry()
        registry.refresh([tmp_path])
        m = registry.get("ruled")
        assert m is not None

        rule_file.write_text("Second", encoding="utf-8")
        os.utime(rule_file, (m.mtime + 10, m.mtime + 10))

        assert registry.is_stale(m)

    def test_empty_roots(self):
        registry = SkillRegistry()
        manifests = registry.refresh([])
        assert manifests == []
        assert registry.names() == []


class TestSkillRegistrySQLite:
    def test_persist_and_load(self, tmp_path):
        _write_skill(
            tmp_path / "skills" / "persisted",
            "name: persisted\n"
            'description: "Persisted."\n'
            "required_tools:\n"
            "  - shell\n"
            "trust_level: reviewed\n"
            "safety_class: read_only\n"
            "examples:\n"
            "  - input: demo\n"
            "    expected: ok\n"
            "tests:\n"
            "  - command: pytest tests/skills\n"
            "performance:\n"
            "  success_rate: 0.8",
        )
        db_path = tmp_path / "test.db"
        conn = sqlite3.connect(str(db_path))
        conn.executescript(
            """CREATE TABLE IF NOT EXISTS skill_registry (
                name TEXT PRIMARY KEY,
                description TEXT NOT NULL DEFAULT '',
                version TEXT NOT NULL DEFAULT '0.1.0',
                content_hash TEXT NOT NULL DEFAULT '',
                path TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            );"""
        )
        conn.close()

        registry = SkillRegistry(db_path=db_path)
        registry.refresh([tmp_path / "skills"])

        rows = registry.load_from_db()
        assert len(rows) == 1
        assert rows[0]["name"] == "persisted"
        assert rows[0]["trust_level"] == "reviewed"
        assert rows[0]["safety_class"] == "read_only"
        assert "shell" in rows[0]["required_tools_json"]

    def test_load_from_db_no_db(self):
        registry = SkillRegistry()
        assert registry.load_from_db() == []
