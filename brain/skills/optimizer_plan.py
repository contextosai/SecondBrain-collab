"""SkillOpt-inspired planning helpers for bounded skill evolution."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

from brain.skills.models import SkillManifest
from brain.skills.validator import SkillValidationSeverity, validate_skill_folder

SLOW_UPDATE_START = "<!-- SLOW_UPDATE_START -->"
SLOW_UPDATE_END = "<!-- SLOW_UPDATE_END -->"
SCHEMA_VERSION = "secondbrain.skill_optimization_plan.v1"
SKILLOPT_SOURCE_URL = "https://arxiv.org/abs/2605.23904"


def build_skill_optimization_plan(
    manifest: SkillManifest,
    *,
    skill_root: Path | None = None,
    objective: str | None = None,
    evidence_paths: Iterable[Path] | None = None,
) -> dict[str, Any]:
    """Return a deterministic optimization plan for a single skill artifact.

    The plan encodes the SkillOpt controls SecondBrain can enforce locally:
    frozen target execution, bounded patch edits, held-out acceptance, rejected
    edit memory, and protected slow-update guidance.
    """
    root = Path(skill_root) if skill_root is not None else manifest.path.parent
    evidence = [Path(path) for path in evidence_paths or []]
    validation = _validation_summary(manifest.path)
    warnings = _plan_warnings(manifest=manifest, validation=validation, evidence=evidence)
    return {
        "schema_version": SCHEMA_VERSION,
        "method": {
            "name": "SkillOpt-inspired text-space skill optimization",
            "source": SKILLOPT_SOURCE_URL,
            "summary": (
                "Train the skill document as external state for a frozen agent by "
                "proposing bounded edits from scored rollouts and accepting only "
                "strict held-out validation improvements."
            ),
        },
        "skill": {
            "name": manifest.name,
            "description": manifest.description,
            "path": str(manifest.path),
            "root": str(root),
            "content_hash": manifest.content_hash,
            "version": manifest.frontmatter.version,
        },
        "objective": objective or f"Improve `{manifest.name}` on replayable scored tasks.",
        "evidence_contract": {
            "required": True,
            "provided_paths": [str(path) for path in evidence],
            "required_fields": [
                "task_id",
                "input_or_goal",
                "trajectory_or_messages",
                "score",
                "verifier_feedback",
            ],
            "split_policy": {
                "train": "rollout evidence used to propose edits",
                "selection": "held-out gate for accepting candidate skills",
                "test": "locked final report split, not used for edit selection",
            },
        },
        "optimizer_contract": {
            "target_model_policy": "frozen during optimization",
            "trainable_artifact": "SKILL.md",
            "deployed_artifact": "best_skill.md",
            "patch_ops": ["append", "insert_after", "replace", "delete"],
            "validation_gate": {
                "policy": "strictly_improves_selection_score",
                "ties": "reject",
                "cache_by": "skill_content_hash",
            },
            "protected_region": {
                "start": SLOW_UPDATE_START,
                "end": SLOW_UPDATE_END,
                "owner": "epoch_boundary_slow_update",
            },
        },
        "default_loop": {
            "epochs": 4,
            "rollout_batch_size": 40,
            "reflection_minibatch_size": 8,
            "accumulation_batches": 1,
            "edit_budget": {
                "initial": 4,
                "floor": 2,
                "schedule": "cosine_decay",
            },
            "slow_update_sample_size": 20,
            "rejected_buffer": {
                "scope": "epoch",
                "stores": ["rejected_edits", "selection_delta", "observed_failure_patterns"],
            },
        },
        "stages": [
            _stage(
                "rollout",
                "Run the frozen target agent with the current skill on train tasks.",
                outputs=["scored trajectories", "tool calls", "verifier feedback"],
            ),
            _stage(
                "failure_reflection",
                "Analyze failure minibatches for recurring, generalizable gaps.",
                outputs=["failure patch proposals"],
            ),
            _stage(
                "success_reflection",
                "Analyze success minibatches to preserve useful procedures not yet encoded.",
                outputs=["success patch proposals"],
            ),
            _stage(
                "merge_and_rank",
                "Deduplicate, resolve conflicts, preserve support counts, then rank under budget.",
                outputs=["bounded edit patch"],
            ),
            _stage(
                "apply_patch",
                "Apply add, insert_after, replace, and delete edits outside the protected region.",
                outputs=["candidate skill", "edit apply report"],
            ),
            _stage(
                "selection_gate",
                "Evaluate the candidate on held-out selection tasks and accept only improvement.",
                outputs=["selection score", "accept_or_reject decision"],
            ),
            _stage(
                "rejected_buffer_update",
                "Store rejected edits and failure patterns as negative feedback for this epoch.",
                outputs=["epoch-local rejected buffer"],
            ),
            _stage(
                "slow_meta_update",
                "At epoch boundaries, compare adjacent skill versions and update protected guidance.",
                outputs=["slow-update guidance", "optimizer-side meta notes"],
            ),
        ],
        "acceptance_criteria": [
            "The target model, harness, and evaluator stay fixed during a run.",
            "Candidate skills are accepted only when selection score strictly improves.",
            "Rejected edits are recorded with the score delta and failure pattern.",
            "Step-level edits never modify the protected slow-update region.",
            "The final artifact is a compact audited skill, not optimizer memory.",
        ],
        "recommended_commands": [
            f"sb skills validate --path {root} --strict",
            f"sb skills show {manifest.name} --path {root} --json",
            "sb quality replay-cases --json",
        ],
        "skill_validation": validation,
        "warnings": warnings,
    }


def _stage(name: str, purpose: str, *, outputs: list[str]) -> dict[str, Any]:
    return {"name": name, "purpose": purpose, "outputs": outputs}


def _validation_summary(skill_dir: Path) -> dict[str, Any]:
    results = validate_skill_folder(skill_dir, strict=True)
    return {
        "valid": not any(item.severity == SkillValidationSeverity.ERROR for item in results),
        "errors": [str(item) for item in results if item.severity == SkillValidationSeverity.ERROR],
        "warnings": [
            str(item) for item in results if item.severity == SkillValidationSeverity.WARNING
        ],
    }


def _plan_warnings(
    *,
    manifest: SkillManifest,
    validation: dict[str, Any],
    evidence: list[Path],
) -> list[str]:
    warnings: list[str] = []
    if validation["errors"]:
        warnings.append("fix skill validation errors before optimization")
    if validation["warnings"]:
        warnings.append("resolve strict validation warnings before treating the skill as trainable")
    if not evidence:
        warnings.append("no scored rollout or replay evidence path was provided")
    missing = [str(path) for path in evidence if not path.exists()]
    if missing:
        warnings.append("evidence paths do not exist: " + ", ".join(missing))
    fm = manifest.frontmatter
    if len(fm.triggers) < 2:
        warnings.append("add at least two concrete trigger phrases before optimization")
    if not fm.tests:
        warnings.append("add skill tests so candidate edits have a local validation hook")
    if not fm.performance:
        warnings.append("add performance metadata to record baseline and candidate scores")
    return warnings


__all__ = [
    "SCHEMA_VERSION",
    "SKILLOPT_SOURCE_URL",
    "SLOW_UPDATE_END",
    "SLOW_UPDATE_START",
    "build_skill_optimization_plan",
]
