"""Deterministic runner helpers for stored Company Brain procedure skills."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from brain.contracts.envelopes import now_iso

from .datastore import CompanyBrainDataStore
from .models import (
    CompanyBrainProcedureSkill,
    CompanyBrainProcedureSkillRun,
    CompanyBrainProcedureSkillRunStep,
)

_SIDE_EFFECT_KEYWORDS: dict[str, str] = {
    "approve": "approval workflow",
    "approved": "approval workflow",
    "approval": "approval workflow",
    "create": "write action",
    "delete": "destructive action",
    "deploy": "production change",
    "email": "external communication",
    "ledger": "financial record update",
    "merge": "repository mutation",
    "production": "production change",
    "publish": "external communication",
    "record": "write action",
    "refund": "financial action",
    "rollback": "production change",
    "send": "external communication",
    "share": "external communication",
    "update": "write action",
    "write": "write action",
}


def dry_run_company_brain_skill(
    store: CompanyBrainDataStore,
    skill_id: str,
    *,
    inputs: dict[str, Any] | None = None,
) -> CompanyBrainProcedureSkillRun:
    """Plan a stored procedure skill without executing side effects.

    The trace is persisted in the standalone Company Brain datastore so agent
    runs have an auditable receipt before P1/P2 action execution exists.
    """
    skill = store.get_procedure_skill(skill_id)
    if skill is None:
        raise ValueError(f"Company Brain skill not found: {skill_id}")

    now = now_iso()
    steps = _planned_steps(skill)
    approval_reasons = _dedupe(
        reason
        for step in steps
        for reason in step.metadata.get("approval_reasons", [])
        if isinstance(reason, str)
    )
    trace = CompanyBrainProcedureSkillRun(
        run_id=_skill_run_id(),
        skill_id=skill.skill_id,
        workspace_id=skill.workspace_id,
        mode="dry_run",
        status="dry_run_completed",
        step_count=len(steps),
        approval_required=bool(approval_reasons),
        inputs=inputs or {},
        steps=steps,
        evidence_receipt_ids=skill.evidence_receipt_ids,
        policy_controls={
            "standalone_datastore": True,
            "side_effects_disabled": True,
            "approval_required_for_side_effects": bool(approval_reasons),
            "approval_required_reasons": approval_reasons,
            "evidence_required": True,
            "evidence_receipt_count": len(skill.evidence_receipt_ids),
        },
        metadata={
            "source_skill_title": skill.title,
            "source_skill_trigger": skill.trigger,
            "source_entry_ids": skill.source_entry_ids,
            "safety_notes": skill.safety_notes,
            "runner": "company_brain.dry_run.v1",
        },
        created_at=now,
        updated_at=now,
        completed_at=now,
    )
    return store.upsert_procedure_skill_run(trace)


def _planned_steps(skill: CompanyBrainProcedureSkill) -> list[CompanyBrainProcedureSkillRunStep]:
    steps: list[CompanyBrainProcedureSkillRunStep] = []
    instructions = skill.instructions or [skill.trigger or skill.title or skill.skill_id]
    for idx, instruction in enumerate(instructions, start=1):
        approval_reasons = _approval_reasons(instruction)
        steps.append(
            CompanyBrainProcedureSkillRunStep(
                step_id=f"{skill.skill_id}.step.{idx}",
                title=instruction,
                status="planned",
                approval_required=bool(approval_reasons),
                evidence_receipt_ids=skill.evidence_receipt_ids,
                metadata={
                    "step_index": idx,
                    "approval_reasons": approval_reasons,
                    "dry_run_only": True,
                },
            )
        )
    return steps


def _approval_reasons(text: str) -> list[str]:
    normalized = text.lower()
    return _dedupe(
        reason for keyword, reason in _SIDE_EFFECT_KEYWORDS.items() if keyword in normalized
    )


def _skill_run_id() -> str:
    return f"skillrun_{uuid4().hex[:24]}"


def _dedupe(values: Any) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        normalized = str(value)
        if normalized in seen:
            continue
        seen.add(normalized)
        result.append(normalized)
    return result
