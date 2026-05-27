from __future__ import annotations

from pathlib import Path

from brain.skills.loader import scan_skill_roots
from brain.skills.optimizer_plan import (
    SCHEMA_VERSION,
    SLOW_UPDATE_END,
    SLOW_UPDATE_START,
    build_skill_optimization_plan,
)


def _write_skill(skill_dir: Path, frontmatter: str, body: str = "# Body") -> Path:
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\n{frontmatter}\n---\n{body}\n",
        encoding="utf-8",
    )
    return skill_dir


def test_build_skill_optimization_plan_encodes_bounded_validation_gate(tmp_path: Path) -> None:
    skills_root = tmp_path / "skills"
    evidence = tmp_path / "rollouts.jsonl"
    evidence.write_text('{"task_id":"t1","score":0.5}\n', encoding="utf-8")
    _write_skill(
        skills_root / "review-skill",
        "\n".join(
            [
                "name: review-skill",
                'description: "Use when reviewing skill optimization behavior."',
                'version: "1.0.0"',
                "triggers:",
                '  - "review skill performance"',
                '  - "improve skill behavior"',
                "negative_triggers: []",
                "allowed_tools: []",
                "required_tools: []",
                "trust_level: local",
                "safety_class: standard",
                "examples:",
                '  - "Plan a bounded skill optimization run."',
                "tests:",
                '  - "sb skills validate --path skills --strict"',
                "performance:",
                "  baseline_score: 0.5",
            ]
        ),
    )
    manifest = scan_skill_roots([skills_root])[0]

    plan = build_skill_optimization_plan(
        manifest,
        skill_root=skills_root,
        objective="Improve review precision from replay evidence.",
        evidence_paths=[evidence],
    )

    assert plan["schema_version"] == SCHEMA_VERSION
    assert plan["skill"]["name"] == "review-skill"
    assert plan["objective"] == "Improve review precision from replay evidence."
    assert plan["optimizer_contract"]["target_model_policy"] == "frozen during optimization"
    assert plan["optimizer_contract"]["patch_ops"] == [
        "append",
        "insert_after",
        "replace",
        "delete",
    ]
    assert (
        plan["optimizer_contract"]["validation_gate"]["policy"]
        == "strictly_improves_selection_score"
    )
    assert plan["optimizer_contract"]["protected_region"] == {
        "start": SLOW_UPDATE_START,
        "end": SLOW_UPDATE_END,
        "owner": "epoch_boundary_slow_update",
    }
    assert plan["default_loop"]["edit_budget"] == {
        "initial": 4,
        "floor": 2,
        "schedule": "cosine_decay",
    }
    assert [stage["name"] for stage in plan["stages"]] == [
        "rollout",
        "failure_reflection",
        "success_reflection",
        "merge_and_rank",
        "apply_patch",
        "selection_gate",
        "rejected_buffer_update",
        "slow_meta_update",
    ]
    assert plan["warnings"] == []


def test_plan_warns_without_scored_evidence(tmp_path: Path) -> None:
    skills_root = tmp_path / "skills"
    _write_skill(
        skills_root / "thin-skill",
        'name: thin-skill\ndescription: "Use when testing thin plans."',
    )
    manifest = scan_skill_roots([skills_root])[0]

    plan = build_skill_optimization_plan(manifest, skill_root=skills_root)

    assert "no scored rollout or replay evidence path was provided" in plan["warnings"]
    assert "add at least two concrete trigger phrases before optimization" in plan["warnings"]
    assert "add skill tests so candidate edits have a local validation hook" in plan["warnings"]
