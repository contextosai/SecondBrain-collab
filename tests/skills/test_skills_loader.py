"""Tests for brain.skills.loader scanning, parsing, and body loading."""

from __future__ import annotations

from pathlib import Path


from brain.skills.loader import (
    parse_frontmatter,
    scan_skill_roots,
    load_skill_body,
    _content_hash,
    _extract_body,
)


def _write_skill(skill_dir: Path, fm_yaml: str, body: str = "# Body\nContent here.") -> Path:
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\n{fm_yaml}\n---\n{body}",
        encoding="utf-8",
    )
    return skill_dir


class TestParseFrontmatter:
    def test_valid(self, tmp_path):
        md = tmp_path / "SKILL.md"
        md.write_text('---\nname: test\ndescription: "Does X."\n---\n# Body\n')
        fm = parse_frontmatter(md)
        assert fm is not None
        assert fm.name == "test"
        assert fm.description == "Does X."

    def test_with_allowed_tools_hyphen(self, tmp_path):
        md = tmp_path / "SKILL.md"
        md.write_text(
            '---\nname: test\ndescription: "Does X."\nallowed-tools:\n  - tool_a\n---\n# Body\n'
        )
        fm = parse_frontmatter(md)
        assert fm is not None
        assert fm.allowed_tools == ["tool_a"]

    def test_governance_aliases_and_string_examples(self, tmp_path):
        md = tmp_path / "SKILL.md"
        md.write_text(
            "---\n"
            "name: test\n"
            'description: "Does X."\n'
            "required-tools:\n"
            "  - shell\n"
            "trust-level: reviewed\n"
            "safety-class: read_only\n"
            "examples:\n"
            "  - run the skill\n"
            "tests:\n"
            "  - pytest tests/skills\n"
            "performance-stats:\n"
            "  success_rate: 0.75\n"
            "---\n"
            "# Body\n"
        )
        fm = parse_frontmatter(md)
        assert fm is not None
        assert fm.required_tools == ["shell"]
        assert fm.trust_level == "reviewed"
        assert fm.safety_class == "read_only"
        assert fm.examples == [{"description": "run the skill"}]
        assert fm.tests == [{"description": "pytest tests/skills"}]
        assert fm.performance == {"success_rate": 0.75}

    def test_invalid_frontmatter_returns_none(self, tmp_path):
        md = tmp_path / "SKILL.md"
        md.write_text("no frontmatter here\n")
        assert parse_frontmatter(md) is None

    def test_missing_required_returns_none(self, tmp_path):
        md = tmp_path / "SKILL.md"
        md.write_text("---\nname: test\n---\n# No desc\n")
        assert parse_frontmatter(md) is None


class TestScanSkillRoots:
    def test_discovers_valid_skills(self, tmp_path):
        _write_skill(tmp_path / "alpha", 'name: alpha\ndescription: "Alpha skill."')
        _write_skill(tmp_path / "beta", 'name: beta\ndescription: "Beta skill."')
        manifests = scan_skill_roots([tmp_path])
        names = {m.name for m in manifests}
        assert names == {"alpha", "beta"}

    def test_skips_invalid_frontmatter(self, tmp_path):
        d = tmp_path / "broken"
        d.mkdir()
        (d / "SKILL.md").write_text("no frontmatter here\n")
        manifests = scan_skill_roots([tmp_path])
        assert len(manifests) == 0

    def test_skips_missing_skill_md(self, tmp_path):
        d = tmp_path / "empty-dir"
        d.mkdir()
        manifests = scan_skill_roots([tmp_path])
        assert len(manifests) == 0

    def test_deduplicates(self, tmp_path):
        _write_skill(tmp_path / "dup", 'name: dup\ndescription: "Dup."')
        manifests = scan_skill_roots([tmp_path, tmp_path])
        assert len(manifests) == 1

    def test_content_hash_populated(self, tmp_path):
        _write_skill(tmp_path / "hashed", 'name: hashed\ndescription: "Hash test."')
        manifests = scan_skill_roots([tmp_path])
        assert manifests[0].content_hash != ""

    def test_content_hash_includes_rule_files(self, tmp_path):
        skill_dir = _write_skill(
            tmp_path / "ruled",
            'name: ruled\ndescription: "Rule hash test."',
        )
        rules_dir = skill_dir / "rules"
        rules_dir.mkdir()
        rule_file = rules_dir / "review.md"
        rule_file.write_text("First version", encoding="utf-8")

        first = scan_skill_roots([tmp_path])[0].content_hash
        rule_file.write_text("Second version", encoding="utf-8")
        second = scan_skill_roots([tmp_path])[0].content_hash

        assert first != second

    def test_nonexistent_root(self, tmp_path):
        manifests = scan_skill_roots([tmp_path / "nonexistent"])
        assert manifests == []


class TestLoadSkillBody:
    def test_loads_body_text(self, tmp_path):
        _write_skill(
            tmp_path / "body-test",
            'name: body-test\ndescription: "Test."',
            body="# Instructions\nDo X.",
        )
        manifests = scan_skill_roots([tmp_path])
        assert len(manifests) == 1
        loaded = load_skill_body(manifests[0])
        assert "# Instructions" in loaded.body
        assert "Do X." in loaded.body
        assert loaded.name == "body-test"

    def test_loads_rule_files_as_linked_content(self, tmp_path):
        skill_dir = _write_skill(
            tmp_path / "rule-test",
            'name: rule-test\ndescription: "Test rules."',
            body="# Instructions\nDo X.",
        )
        rules_dir = skill_dir / "rules"
        rules_dir.mkdir()
        (rules_dir / "quality.md").write_text("Always verify the final answer.", encoding="utf-8")

        manifests = scan_skill_roots([tmp_path])
        loaded = load_skill_body(manifests[0])

        assert loaded.linked_files == {
            "rules/quality.md": "Always verify the final answer.",
        }


class TestExtractBody:
    def test_with_frontmatter(self, tmp_path):
        md = tmp_path / "SKILL.md"
        md.write_text("---\nname: test\n---\n# Body\nContent.\n")
        assert "# Body" in _extract_body(md)

    def test_without_frontmatter(self, tmp_path):
        md = tmp_path / "SKILL.md"
        md.write_text("# Just body\nNo frontmatter.\n")
        assert "# Just body" in _extract_body(md)


class TestContentHash:
    def test_deterministic(self):
        assert _content_hash("hello") == _content_hash("hello")

    def test_different_for_different_input(self):
        assert _content_hash("hello") != _content_hash("world")
