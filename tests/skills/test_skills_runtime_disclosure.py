"""Tests for brain.skills.runtime progressive disclosure APIs."""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.skills.runtime import (
    format_skill_context,
    list_metadata,
    load_selected,
    open_linked_file,
)


def _write_skill(skill_dir: Path, fm_yaml: str, body: str = "# Body") -> Path:
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\n{fm_yaml}\n---\n{body}",
        encoding="utf-8",
    )
    return skill_dir


class TestListMetadata:
    def test_returns_manifests(self, tmp_path):
        _write_skill(tmp_path / "alpha", 'name: alpha\ndescription: "Alpha."')
        manifests = list_metadata([tmp_path])
        assert len(manifests) == 1
        assert manifests[0].name == "alpha"

    def test_empty_roots(self, tmp_path):
        manifests = list_metadata([tmp_path / "nope"])
        assert manifests == []


class TestLoadSelected:
    def test_loads_requested_skills(self, tmp_path):
        _write_skill(tmp_path / "a", 'name: a\ndescription: "A."', body="# Instructions A")
        _write_skill(tmp_path / "b", 'name: b\ndescription: "B."', body="# Instructions B")
        manifests = list_metadata([tmp_path])

        loaded = load_selected(manifests, ["a"])
        assert len(loaded) == 1
        assert loaded[0].name == "a"
        assert "Instructions A" in loaded[0].body

    def test_skips_unknown_names(self, tmp_path):
        _write_skill(tmp_path / "x", 'name: x\ndescription: "X."')
        manifests = list_metadata([tmp_path])
        loaded = load_selected(manifests, ["nonexistent"])
        assert loaded == []


class TestFormatSkillContext:
    def test_renders_rule_files_for_selected_skills(self, tmp_path):
        skill_dir = _write_skill(
            tmp_path / "reviewer",
            'name: reviewer\ndescription: "Reviews work."',
            body="# Instructions\nReview carefully.",
        )
        rules_dir = skill_dir / "rules"
        rules_dir.mkdir()
        (rules_dir / "quality.md").write_text("Check tests before final handoff.")
        manifests = list_metadata([tmp_path])
        loaded = load_selected(manifests, ["reviewer"])

        context = format_skill_context(loaded)

        assert context is not None
        assert "[Selected Skills]" in context
        assert "rules/quality.md" in context
        assert "Check tests before final handoff." in context


class TestOpenLinkedFile:
    def test_reads_reference_file(self, tmp_path):
        skill_dir = _write_skill(tmp_path / "ref-skill", 'name: ref-skill\ndescription: "Ref."')
        refs_dir = skill_dir / "references"
        refs_dir.mkdir()
        (refs_dir / "guide.md").write_text("# Guide content")
        manifests = list_metadata([tmp_path])
        content = open_linked_file(manifests[0], "references/guide.md")
        assert "Guide content" in content

    def test_reads_assets_file(self, tmp_path):
        skill_dir = _write_skill(
            tmp_path / "asset-skill", 'name: asset-skill\ndescription: "Asset."'
        )
        assets_dir = skill_dir / "assets"
        assets_dir.mkdir()
        (assets_dir / "template.txt").write_text("template content")
        manifests = list_metadata([tmp_path])
        content = open_linked_file(manifests[0], "assets/template.txt")
        assert "template content" in content

    def test_reads_rules_file(self, tmp_path):
        skill_dir = _write_skill(tmp_path / "rules-skill", 'name: rules-skill\ndescription: "R."')
        rules_dir = skill_dir / "rules"
        rules_dir.mkdir()
        (rules_dir / "guardrail.md").write_text("guardrail content")
        manifests = list_metadata([tmp_path])
        content = open_linked_file(manifests[0], "rules/guardrail.md")
        assert "guardrail content" in content

    def test_rejects_absolute_path(self, tmp_path):
        _write_skill(tmp_path / "abs-skill", 'name: abs-skill\ndescription: "Abs."')
        manifests = list_metadata([tmp_path])
        with pytest.raises(ValueError, match="Absolute paths"):
            open_linked_file(manifests[0], "/etc/passwd")

    def test_rejects_path_traversal(self, tmp_path):
        _write_skill(tmp_path / "trav-skill", 'name: trav-skill\ndescription: "Trav."')
        manifests = list_metadata([tmp_path])
        with pytest.raises(ValueError, match="Path traversal"):
            open_linked_file(manifests[0], "references/../../etc/passwd")

    def test_rejects_symlink_escape_with_shared_prefix(self, tmp_path):
        skill_dir = _write_skill(tmp_path / "link-skill", 'name: link-skill\ndescription: "L."')
        refs_dir = skill_dir / "references"
        refs_dir.mkdir()
        outside_dir = tmp_path / "link-skill-outside"
        outside_dir.mkdir()
        outside_file = outside_dir / "secret.md"
        outside_file.write_text("outside")
        (refs_dir / "escape.md").symlink_to(outside_file)
        manifests = list_metadata([tmp_path])
        with pytest.raises(ValueError, match="escapes"):
            open_linked_file(manifests[0], "references/escape.md")

    def test_rejects_non_allowed_prefix(self, tmp_path):
        _write_skill(tmp_path / "bad-prefix", 'name: bad-prefix\ndescription: "Bad."')
        manifests = list_metadata([tmp_path])
        with pytest.raises(ValueError, match="must be under"):
            open_linked_file(manifests[0], "secret/file.txt")

    def test_file_not_found(self, tmp_path):
        skill_dir = _write_skill(tmp_path / "missing-file", 'name: missing-file\ndescription: "M."')
        (skill_dir / "references").mkdir()
        manifests = list_metadata([tmp_path])
        with pytest.raises(FileNotFoundError):
            open_linked_file(manifests[0], "references/nonexistent.md")
