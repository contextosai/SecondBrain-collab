"""Tests for brain.skills.validator strict validation rules."""

from __future__ import annotations

from pathlib import Path

from brain.skills.validator import (
    SkillValidationSeverity,
    parse_frontmatter_raw,
    validate_skill_folder,
)


def _write_skill(skill_dir: Path, frontmatter: str, body: str = "# Body") -> Path:
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\n{frontmatter}\n---\n{body}",
        encoding="utf-8",
    )
    return skill_dir


class TestValidateSkillFolder:
    def test_valid_minimal(self, tmp_path):
        d = _write_skill(
            tmp_path / "my-skill",
            'name: my-skill\ndescription: "Does X. Use when Y."',
        )
        errors = validate_skill_folder(d)
        assert not any(e.severity == SkillValidationSeverity.ERROR for e in errors)

    def test_not_a_directory(self, tmp_path):
        f = tmp_path / "not-a-dir.txt"
        f.write_text("hi")
        errors = validate_skill_folder(f)
        assert any(e.rule == "is-directory" for e in errors)

    def test_folder_not_kebab_case(self, tmp_path):
        d = _write_skill(
            tmp_path / "MySkill",
            'name: MySkill\ndescription: "Does X."',
        )
        errors = validate_skill_folder(d)
        assert any(e.rule == "folder-kebab-case" for e in errors)

    def test_folder_with_underscore(self, tmp_path):
        d = _write_skill(
            tmp_path / "my_skill",
            'name: my_skill\ndescription: "Does X."',
        )
        errors = validate_skill_folder(d)
        assert any(e.rule == "folder-kebab-case" for e in errors)

    def test_reserved_name_claude(self, tmp_path):
        d = _write_skill(
            tmp_path / "claude-helper",
            'name: claude-helper\ndescription: "Does X."',
        )
        errors = validate_skill_folder(d)
        assert any(e.rule == "reserved-name" for e in errors)

    def test_reserved_name_anthropic(self, tmp_path):
        d = _write_skill(
            tmp_path / "anthropic-tool",
            'name: anthropic-tool\ndescription: "Does X."',
        )
        errors = validate_skill_folder(d)
        assert any(e.rule == "reserved-name" for e in errors)

    def test_missing_skill_md(self, tmp_path):
        d = tmp_path / "no-skill"
        d.mkdir()
        errors = validate_skill_folder(d)
        assert any(e.rule == "skill-md-required" for e in errors)

    def test_readme_present_warning(self, tmp_path):
        d = _write_skill(
            tmp_path / "has-readme",
            'name: has-readme\ndescription: "Does X."',
        )
        (d / "README.md").write_text("# Readme")
        errors = validate_skill_folder(d, strict=False)
        readme_errors = [e for e in errors if e.rule == "no-readme"]
        assert len(readme_errors) == 1
        assert readme_errors[0].severity == SkillValidationSeverity.WARNING

    def test_readme_present_strict_error(self, tmp_path):
        d = _write_skill(
            tmp_path / "has-readme",
            'name: has-readme\ndescription: "Does X."',
        )
        (d / "README.md").write_text("# Readme")
        errors = validate_skill_folder(d, strict=True)
        readme_errors = [e for e in errors if e.rule == "no-readme"]
        assert len(readme_errors) == 1
        assert readme_errors[0].severity == SkillValidationSeverity.ERROR

    def test_rules_folder_accepts_markdown_files(self, tmp_path):
        d = _write_skill(
            tmp_path / "has-rules",
            'name: has-rules\ndescription: "Use when checking rules."',
        )
        rules_dir = d / "rules"
        rules_dir.mkdir()
        (rules_dir / "quality.md").write_text("Check quality.", encoding="utf-8")
        errors = validate_skill_folder(d, strict=True)
        assert not any(e.rule.startswith("rules-") for e in errors)

    def test_rules_folder_warns_for_unsupported_file_type(self, tmp_path):
        d = _write_skill(
            tmp_path / "bad-rules",
            'name: bad-rules\ndescription: "Use when checking rules."',
        )
        rules_dir = d / "rules"
        rules_dir.mkdir()
        (rules_dir / "quality.bin").write_bytes(b"\x00\x01")
        errors = validate_skill_folder(d)
        assert any(
            e.rule == "rules-file-type" and e.severity == SkillValidationSeverity.WARNING
            for e in errors
        )

    def test_missing_required_name(self, tmp_path):
        d = _write_skill(
            tmp_path / "no-name",
            'description: "Does X."',
        )
        errors = validate_skill_folder(d)
        assert any(e.rule == "required-field" and "name" in e.message for e in errors)

    def test_missing_required_description(self, tmp_path):
        d = _write_skill(
            tmp_path / "no-desc",
            "name: no-desc",
        )
        errors = validate_skill_folder(d)
        assert any(e.rule == "required-field" and "description" in e.message for e in errors)

    def test_name_not_kebab_case(self, tmp_path):
        d = _write_skill(
            tmp_path / "bad-name",
            'name: BadName\ndescription: "Does X."',
        )
        errors = validate_skill_folder(d)
        assert any(e.rule == "name-kebab-case" for e in errors)

    def test_name_folder_mismatch(self, tmp_path):
        d = _write_skill(
            tmp_path / "folder-name",
            'name: other-name\ndescription: "Does X."',
        )
        errors = validate_skill_folder(d)
        assert any(e.rule == "name-matches-folder" for e in errors)

    def test_description_too_long(self, tmp_path):
        d = _write_skill(
            tmp_path / "long-desc",
            f'name: long-desc\ndescription: "{"x" * 1025}"',
        )
        errors = validate_skill_folder(d)
        assert any(e.rule == "description-length" for e in errors)

    def test_angle_brackets_in_description(self, tmp_path):
        d = _write_skill(
            tmp_path / "bracket-desc",
            'name: bracket-desc\ndescription: "Use <html> tags"',
        )
        errors = validate_skill_folder(d)
        assert any(e.rule == "no-angle-brackets" for e in errors)

    def test_angle_brackets_in_triggers(self, tmp_path):
        d = _write_skill(
            tmp_path / "bracket-trig",
            'name: bracket-trig\ndescription: "Fine"\ntriggers:\n  - "use <this>"',
        )
        errors = validate_skill_folder(d)
        assert any(e.rule == "no-angle-brackets" for e in errors)

    def test_missing_yaml_delimiters(self, tmp_path):
        d = tmp_path / "no-delim"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text("name: no-delim\ndescription: oops\n")
        errors = validate_skill_folder(d)
        assert any(e.rule == "frontmatter-delimiters" for e in errors)

    def test_missing_closing_delimiter(self, tmp_path):
        d = tmp_path / "no-close"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text("---\nname: no-close\ndescription: oops\n")
        errors = validate_skill_folder(d)
        assert any(e.rule == "frontmatter-delimiters" for e in errors)

    def test_invalid_yaml(self, tmp_path):
        d = tmp_path / "bad-yaml"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text("---\n: invalid: [yaml\n---\n# Body\n")
        errors = validate_skill_folder(d)
        assert any(e.rule == "yaml-parse" for e in errors)

    def test_strict_trigger_hint_warning(self, tmp_path):
        d = _write_skill(
            tmp_path / "no-trigger",
            'name: no-trigger\ndescription: "Just a plain description without triggers."',
        )
        errors = validate_skill_folder(d, strict=True)
        assert any(e.rule == "description-trigger-hint" for e in errors)

    def test_strict_trigger_hint_with_explicit_triggers(self, tmp_path):
        d = _write_skill(
            tmp_path / "has-triggers",
            'name: has-triggers\ndescription: "Plain desc."\ntriggers:\n  - "do thing"',
        )
        errors = validate_skill_folder(d, strict=True)
        assert not any(e.rule == "description-trigger-hint" for e in errors)

    def test_strict_warns_for_weak_trigger_guidance(self, tmp_path):
        d = _write_skill(
            tmp_path / "weak-triggers",
            'name: weak-triggers\ndescription: "Use when testing weak triggers."\ntriggers:\n  - "TODO add trigger phrase"',  # noqa: E501
        )
        errors = validate_skill_folder(d, strict=True)
        warning_rules = {e.rule for e in errors if e.severity == SkillValidationSeverity.WARNING}
        assert "strict-trigger-guidance" in warning_rules

    def test_strict_accepts_multiple_concrete_triggers(self, tmp_path):
        d = _write_skill(
            tmp_path / "good-triggers",
            "\n".join(
                [
                    "name: good-triggers",
                    'description: "Use when testing clear triggers."',
                    "triggers:",
                    '  - "write documentation"',
                    '  - "update a user guide"',
                ]
            ),
        )
        errors = validate_skill_folder(d, strict=True)
        assert not any(e.rule == "strict-trigger-guidance" for e in errors)

    def test_invalid_trust_level_and_safety_class(self, tmp_path):
        d = _write_skill(
            tmp_path / "bad-governance",
            'name: bad-governance\ndescription: "Does X."\ntrust_level: root\nsafety_class: unsafe',
        )
        errors = validate_skill_folder(d)
        assert any(e.rule == "trust-level" for e in errors)
        assert any(e.rule == "safety-class" for e in errors)

    def test_strict_warns_for_missing_procedural_memory_fields(self, tmp_path):
        d = _write_skill(
            tmp_path / "thin-skill",
            'name: thin-skill\ndescription: "Use when testing thin skills."',
        )
        errors = validate_skill_folder(d, strict=True)
        warning_rules = {e.rule for e in errors if e.severity == SkillValidationSeverity.WARNING}
        assert "strict-examples" in warning_rules
        assert "strict-tests" in warning_rules
        assert "strict-performance" in warning_rules

    def test_bundled_claude_style_skill_packs_validate_strict(self):
        repo_root = Path(__file__).resolve().parents[2]
        skill_names = {
            "artifact-generation",
            "codex-prompting",
            "context-refinery",
            "repo-maintenance",
        }

        for skill_name in skill_names:
            errors = validate_skill_folder(repo_root / "skills" / skill_name, strict=True)
            assert not [
                error for error in errors if error.severity == SkillValidationSeverity.ERROR
            ], f"{skill_name}: {errors}"

    def test_strict_treats_empty_required_tools_as_declared(self, tmp_path):
        d = _write_skill(
            tmp_path / "declared-tools",
            "\n".join(
                [
                    "name: declared-tools",
                    'description: "Use when testing declared tool metadata."',
                    'version: "1.0.0"',
                    "examples:",
                    "  - example",
                    "tests:",
                    "  - validator",
                    "required_tools: []",
                    "performance:",
                    "  notes: none",
                ]
            ),
        )
        errors = validate_skill_folder(d, strict=True)
        warning_rules = {e.rule for e in errors if e.severity == SkillValidationSeverity.WARNING}
        assert "strict-required_tools" not in warning_rules


class TestParseFrontmatterRaw:
    def test_valid(self, tmp_path):
        md = tmp_path / "SKILL.md"
        md.write_text('---\nname: test\ndescription: "desc"\n---\n# Body\n')
        fm, errors = parse_frontmatter_raw(md)
        assert fm is not None
        assert fm["name"] == "test"
        assert not errors

    def test_not_a_mapping(self, tmp_path):
        md = tmp_path / "SKILL.md"
        md.write_text("---\n- list\n- item\n---\n# Body\n")
        fm, errors = parse_frontmatter_raw(md)
        assert fm is None
        assert any(e.rule == "frontmatter-type" for e in errors)
