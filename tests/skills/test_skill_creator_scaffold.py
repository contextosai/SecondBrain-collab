from __future__ import annotations

from pathlib import Path

import yaml

from brain.skills.creator import (
    CREATION_BRIEF_SCHEMA_VERSION,
    EVAL_CASES_SCHEMA_VERSION,
    SkillScaffoldSpec,
    build_creation_brief_yaml,
    build_eval_cases_yaml,
    build_skill_scaffold,
)
from brain.skills.optimizer_plan import SLOW_UPDATE_END, SLOW_UPDATE_START
from brain.skills.validator import (
    SkillValidationSeverity,
    parse_frontmatter_raw,
    validate_skill_folder,
)


def test_skill_creator_scaffold_is_optimizer_ready_and_valid(tmp_path: Path) -> None:
    spec = SkillScaffoldSpec(
        name="briefing-writer",
        description="Use when writing a concise briefing skill from source notes.",
        triggers=["write an executive briefing", "turn notes into a briefing"],
        negative_triggers=["optimize an existing skill"],
        instructions=[
            "Collect the audience, source notes, and target length.",
            "Draft the briefing.",
        ],
        examples=["Write a one-page product launch briefing."],
        success_criteria=["Briefing cites source notes and stays within the requested length."],
        failure_modes=["Do not invent source material."],
        validation_commands=["sb skills validate --path skills --strict"],
        allowed_tools=["web.search"],
        required_tools=["filesystem.write"],
        trust_level="reviewed",
        safety_class="write",
    )

    files = build_skill_scaffold(spec)

    skill_dir = tmp_path / "briefing-writer"
    for relative_path, content in files.items():
        output_path = skill_dir / relative_path
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(content, encoding="utf-8")

    skill_text = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    assert "## Activation Boundary" in skill_text
    assert "## Evidence Contract" in skill_text
    assert "## Capability Contract" in skill_text
    assert "## Slow Update Guidance" in skill_text
    assert SLOW_UPDATE_START in skill_text
    assert SLOW_UPDATE_END in skill_text
    assert "references/eval_cases.yaml" in skill_text
    assert "references/creation_brief.yaml" in skill_text

    frontmatter, errors = parse_frontmatter_raw(skill_dir / "SKILL.md")
    assert errors == []
    assert frontmatter is not None
    assert frontmatter["performance"]["eval_cases"] == "references/eval_cases.yaml"
    assert frontmatter["performance"]["creation_brief"] == "references/creation_brief.yaml"
    assert frontmatter["allowed_tools"] == ["web.search", "filesystem.write"]
    assert frontmatter["required_tools"] == ["filesystem.write"]
    assert frontmatter["trust_level"] == "reviewed"
    assert frontmatter["safety_class"] == "write"
    assert frontmatter["triggers"] == [
        "write an executive briefing",
        "turn notes into a briefing",
    ]

    validation = validate_skill_folder(skill_dir, strict=True)
    assert [item for item in validation if item.severity == SkillValidationSeverity.ERROR] == []
    assert [item for item in validation if item.severity == SkillValidationSeverity.WARNING] == []


def test_creation_brief_captures_capability_contract_and_readiness() -> None:
    payload = yaml.safe_load(
        build_creation_brief_yaml(
            SkillScaffoldSpec(
                name="briefing-writer",
                description="Use when writing a concise briefing skill.",
                triggers=["write an executive briefing", "turn notes into a briefing"],
                negative_triggers=["optimize an existing skill"],
                success_criteria=["Briefing satisfies the requested audience and length."],
                failure_modes=["Do not invent source material."],
                allowed_tools=["web.search"],
                required_tools=["filesystem.write"],
                trust_level="reviewed",
                safety_class="write",
            )
        )
    )

    assert payload["schema_version"] == CREATION_BRIEF_SCHEMA_VERSION
    assert payload["skill"]["trainable_artifact"] == "SKILL.md"
    assert payload["capability_contract"] == {
        "allowed_tools": ["web.search", "filesystem.write"],
        "required_tools": ["filesystem.write"],
        "trust_level": "reviewed",
        "safety_class": "write",
    }
    assert payload["optimizer_handoff"]["selection_gate"] == "candidate_score > baseline_score"
    assert payload["readiness_gaps"] == []


def test_eval_cases_seed_train_selection_and_test_splits() -> None:
    payload = yaml.safe_load(
        build_eval_cases_yaml(
            SkillScaffoldSpec(
                name="briefing-writer",
                description="Use when writing a concise briefing skill.",
                triggers=["write an executive briefing", "turn notes into a briefing"],
                negative_triggers=["optimize an existing skill"],
                success_criteria=["Briefing satisfies the requested audience and length."],
            )
        )
    )

    assert payload["schema_version"] == EVAL_CASES_SCHEMA_VERSION
    assert set(payload["cases"]) == {"train", "selection", "test"}
    assert payload["cases"]["train"][0]["expected_activation"] is True
    assert payload["cases"]["selection"][0]["expected_activation"] is True
    assert payload["cases"]["selection"][1]["expected_activation"] is False
    assert payload["scoring"] == {
        "metric": "pass_rate",
        "selection_gate": "candidate_score > baseline_score",
        "ties": "reject",
    }
