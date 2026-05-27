"""Scaffold helpers for evidence-ready skill creation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import yaml

from brain.skills.optimizer_plan import SLOW_UPDATE_END, SLOW_UPDATE_START

EVAL_CASES_SCHEMA_VERSION = "secondbrain.skill_eval_cases.v1"
CREATION_BRIEF_SCHEMA_VERSION = "secondbrain.skill_creation_brief.v1"


@dataclass(frozen=True)
class SkillScaffoldSpec:
    """Inputs for creating a new skill scaffold."""

    name: str
    description: str
    triggers: list[str] = field(default_factory=list)
    negative_triggers: list[str] = field(default_factory=list)
    instructions: list[str] = field(default_factory=list)
    examples: list[str] = field(default_factory=list)
    success_criteria: list[str] = field(default_factory=list)
    failure_modes: list[str] = field(default_factory=list)
    validation_commands: list[str] = field(default_factory=list)
    allowed_tools: list[str] = field(default_factory=list)
    required_tools: list[str] = field(default_factory=list)
    trust_level: str = "local"
    safety_class: str = "standard"
    include_eval_cases: bool = True
    include_slow_update: bool = True
    include_creation_brief: bool = True


def build_skill_scaffold(spec: SkillScaffoldSpec) -> dict[str, str]:
    """Return relative scaffold paths and their file contents."""
    files = {"SKILL.md": build_skill_markdown(spec)}
    if spec.include_eval_cases:
        files["references/eval_cases.yaml"] = build_eval_cases_yaml(spec)
    if spec.include_creation_brief:
        files["references/creation_brief.yaml"] = build_creation_brief_yaml(spec)
    return files


def build_skill_markdown(spec: SkillScaffoldSpec) -> str:
    """Build an optimizer-ready SKILL.md artifact for a new skill."""
    triggers = _clean_list(spec.triggers) or [
        f"create {spec.name.replace('-', ' ')} workflow",
        f"use {spec.name.replace('-', ' ')}",
    ]
    negative_triggers = _clean_list(spec.negative_triggers)
    instructions = _clean_list(spec.instructions) or [
        "Clarify the user's goal and required inputs before acting.",
        "Follow the workflow steps in order and keep outputs concrete.",
        "Validate the result with the commands or checks listed for this skill.",
    ]
    examples = _clean_list(spec.examples) or [
        f"Use {spec.name.replace('-', ' ')} for a matching user request."
    ]
    success_criteria = _clean_list(spec.success_criteria) or [
        "The skill activates only for its intended workflow.",
        "The final response includes the requested artifact or clear next action.",
        "Validation commands pass or skipped checks are reported explicitly.",
    ]
    failure_modes = _clean_list(spec.failure_modes) or [
        "Do not activate for adjacent workflows covered by another skill.",
        "Do not rely on hidden assumptions when required inputs are missing.",
    ]
    validation_commands = _clean_list(spec.validation_commands) or [
        "sb skills validate --path skills --strict"
    ]
    required_tools = _clean_list(spec.required_tools)
    allowed_tools = _unique(_clean_list(spec.allowed_tools) + required_tools)

    frontmatter: dict[str, Any] = {
        "name": spec.name,
        "description": spec.description,
        "version": "1.0.0",
        "triggers": triggers,
        "negative_triggers": negative_triggers,
        "allowed_tools": allowed_tools,
        "required_tools": required_tools,
        "trust_level": spec.trust_level,
        "safety_class": spec.safety_class,
        "examples": examples,
        "tests": validation_commands,
        "performance": {
            "baseline_score": None,
            "eval_cases": "references/eval_cases.yaml" if spec.include_eval_cases else None,
            "creation_brief": "references/creation_brief.yaml"
            if spec.include_creation_brief
            else None,
            "notes": "Populate baseline_score after the first replay or manual eval run.",
        },
    }
    if not spec.include_eval_cases:
        frontmatter["performance"].pop("eval_cases")
    if not spec.include_creation_brief:
        frontmatter["performance"].pop("creation_brief")

    title = spec.name.replace("-", " ").title()
    body = [
        f"# {title}",
        "",
        "## Purpose",
        "",
        spec.description,
        "",
        "## Activation Boundary",
        "",
        "Use this skill when:",
        *_bullet_lines(triggers),
        "",
        "Do not use this skill when:",
        *_bullet_lines(negative_triggers or ["The request belongs to a more specific skill."]),
        "",
        "## Instructions",
        "",
        *_numbered_lines(instructions),
        "",
        "## Evidence Contract",
        "",
        "- Treat the skill text as the trainable artifact and keep the target model, tools, and evaluator fixed during optimization runs.",
        "- Keep train examples for editing, selection examples for candidate acceptance, and test examples for final reporting.",
        "- Accept future edits only when held-out selection evidence improves, and record rejected edits with the failure pattern they attempted to solve.",
        "",
        "## Capability Contract",
        "",
        f"- Trust level: `{spec.trust_level}`",
        f"- Safety class: `{spec.safety_class}`",
        "- Required tools: "
        + (", ".join(f"`{tool}`" for tool in required_tools) if required_tools else "none"),
        "- Allowed tools: "
        + (", ".join(f"`{tool}`" for tool in allowed_tools) if allowed_tools else "none"),
        "- Ask before escalating beyond the declared safety class or tool contract.",
        "",
        "## Success Criteria",
        "",
        *_bullet_lines(success_criteria),
        "",
        "## Failure Modes",
        "",
        *_bullet_lines(failure_modes),
        "",
        "## Examples",
        "",
        *_bullet_lines(examples),
        "",
        "## Validation",
        "",
        *_bullet_lines(validation_commands),
    ]
    if spec.include_slow_update:
        body.extend(
            [
                "",
                "## Slow Update Guidance",
                "",
                SLOW_UPDATE_START,
                "- Update this region only after comparing accepted skill versions across an epoch.",
                "- Store durable guidance here when repeated selection wins show the same generalizable pattern.",
                SLOW_UPDATE_END,
            ]
        )
    body.extend(
        [
            "",
            "## Troubleshooting",
            "",
            "| Symptom | Likely cause | Fix |",
            "| --- | --- | --- |",
            "| Skill activates too often | Trigger boundary is too broad | Add negative triggers and a counterexample to `references/eval_cases.yaml` |",
            "| Optimizer cannot score candidates | Missing eval split or baseline | Add scored train/selection/test cases and set `performance.baseline_score` |",
            "| Validation is subjective | Success criteria are not observable | Rewrite criteria as concrete checks |",
        ]
    )

    frontmatter_yaml = yaml.safe_dump(frontmatter, sort_keys=False, allow_unicode=False).strip()
    return f"---\n{frontmatter_yaml}\n---\n\n" + "\n".join(body) + "\n"


def build_eval_cases_yaml(spec: SkillScaffoldSpec) -> str:
    """Build train/selection/test eval cases for a newly created skill."""
    triggers = _clean_list(spec.triggers) or [
        f"create {spec.name.replace('-', ' ')} workflow",
        f"use {spec.name.replace('-', ' ')}",
    ]
    negative_triggers = _clean_list(spec.negative_triggers) or [
        "delete this skill",
        "optimize an existing skill",
    ]
    success_criteria = _clean_list(spec.success_criteria) or [
        "The response follows the skill instructions.",
        "The result is concrete and validation-ready.",
    ]
    cases: dict[str, Any] = {
        "schema_version": EVAL_CASES_SCHEMA_VERSION,
        "skill": spec.name,
        "split_policy": {
            "train": "Used to propose edits and collect failure reflections.",
            "selection": "Held-out acceptance gate for candidate skills; reject ties.",
            "test": "Locked final-report split, not used for edit selection.",
        },
        "cases": {
            "train": [
                _activation_case(
                    "train-positive-1",
                    triggers[0],
                    expected_activation=True,
                    success_criteria=success_criteria,
                )
            ],
            "selection": [
                _activation_case(
                    "selection-positive-1",
                    triggers[min(1, len(triggers) - 1)],
                    expected_activation=True,
                    success_criteria=success_criteria,
                ),
                _activation_case(
                    "selection-negative-1",
                    negative_triggers[0],
                    expected_activation=False,
                    success_criteria=["The skill is not selected for this request."],
                ),
            ],
            "test": [
                _activation_case(
                    "test-positive-1",
                    f"use {spec.name.replace('-', ' ')} on a locked held-out request",
                    expected_activation=True,
                    success_criteria=success_criteria,
                )
            ],
        },
        "scoring": {
            "metric": "pass_rate",
            "selection_gate": "candidate_score > baseline_score",
            "ties": "reject",
        },
    }
    return yaml.safe_dump(cases, sort_keys=False, allow_unicode=False)


def build_creation_brief_yaml(spec: SkillScaffoldSpec) -> str:
    """Build the machine-readable creation intent for a newly scaffolded skill."""
    triggers = _clean_list(spec.triggers) or [
        f"create {spec.name.replace('-', ' ')} workflow",
        f"use {spec.name.replace('-', ' ')}",
    ]
    negative_triggers = _clean_list(spec.negative_triggers) or [
        "The request belongs to a more specific skill."
    ]
    validation_commands = _clean_list(spec.validation_commands) or [
        "sb skills validate --path skills --strict"
    ]
    required_tools = _clean_list(spec.required_tools)
    allowed_tools = _unique(_clean_list(spec.allowed_tools) + required_tools)
    payload: dict[str, Any] = {
        "schema_version": CREATION_BRIEF_SCHEMA_VERSION,
        "skill": {
            "name": spec.name,
            "description": spec.description,
            "version": "1.0.0",
            "trainable_artifact": "SKILL.md",
        },
        "activation_boundary": {
            "triggers": triggers,
            "negative_triggers": negative_triggers,
        },
        "capability_contract": {
            "allowed_tools": allowed_tools,
            "required_tools": required_tools,
            "trust_level": spec.trust_level,
            "safety_class": spec.safety_class,
        },
        "evidence_readiness": {
            "eval_cases": "references/eval_cases.yaml" if spec.include_eval_cases else None,
            "success_criteria": _clean_list(spec.success_criteria),
            "failure_modes": _clean_list(spec.failure_modes),
            "validation_commands": validation_commands,
        },
        "optimizer_handoff": {
            "target_model_policy": "freeze target model, tools, and evaluator during optimization",
            "selection_gate": "candidate_score > baseline_score",
            "ties": "reject",
            "protected_region": {
                "start": SLOW_UPDATE_START if spec.include_slow_update else None,
                "end": SLOW_UPDATE_END if spec.include_slow_update else None,
            },
        },
        "readiness_gaps": _readiness_gaps(
            triggers=triggers,
            negative_triggers=negative_triggers,
            success_criteria=_clean_list(spec.success_criteria),
            failure_modes=_clean_list(spec.failure_modes),
            validation_commands=validation_commands,
            required_tools=required_tools,
            allowed_tools=allowed_tools,
        ),
    }
    if payload["evidence_readiness"]["eval_cases"] is None:
        payload["evidence_readiness"].pop("eval_cases")
    if not spec.include_slow_update:
        payload["optimizer_handoff"].pop("protected_region")
    return yaml.safe_dump(payload, sort_keys=False, allow_unicode=False)


def _readiness_gaps(
    *,
    triggers: list[str],
    negative_triggers: list[str],
    success_criteria: list[str],
    failure_modes: list[str],
    validation_commands: list[str],
    required_tools: list[str],
    allowed_tools: list[str],
) -> list[str]:
    gaps: list[str] = []
    if len(triggers) < 2:
        gaps.append("add at least two concrete trigger phrases")
    if not negative_triggers:
        gaps.append("add at least one negative trigger")
    if not success_criteria:
        gaps.append("add observable success criteria")
    if not failure_modes:
        gaps.append("add known failure modes or adjacent-workflow boundaries")
    if not validation_commands:
        gaps.append("add at least one validation command")
    missing_allowed = [tool for tool in required_tools if tool not in allowed_tools]
    if missing_allowed:
        gaps.append(
            "required tools should also be listed in allowed_tools: " + ", ".join(missing_allowed)
        )
    return gaps


def _activation_case(
    case_id: str,
    user_input: str,
    *,
    expected_activation: bool,
    success_criteria: list[str],
) -> dict[str, Any]:
    return {
        "id": case_id,
        "input": user_input,
        "expected_activation": expected_activation,
        "success_criteria": success_criteria,
    }


def _clean_list(values: list[str]) -> list[str]:
    return [item.strip() for item in values if item.strip()]


def _unique(values: list[str]) -> list[str]:
    return list(dict.fromkeys(values))


def _bullet_lines(values: list[str]) -> list[str]:
    return [f"- {value}" for value in values]


def _numbered_lines(values: list[str]) -> list[str]:
    return [f"{idx}. {value}" for idx, value in enumerate(values, start=1)]


__all__ = [
    "CREATION_BRIEF_SCHEMA_VERSION",
    "EVAL_CASES_SCHEMA_VERSION",
    "SkillScaffoldSpec",
    "build_creation_brief_yaml",
    "build_eval_cases_yaml",
    "build_skill_markdown",
    "build_skill_scaffold",
]
