"""Bridge skill optimizer gate outcomes into the Antahkarana stack."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from brain.antahkarana.builder import build_stack
from brain.antahkarana.contracts import Guna, Impulse, LayerID, Vritti
from brain.antahkarana.stack import AntahkaranaStack
from brain.skills.selection_gate import SkillSelectionGateResult

SCHEMA_VERSION = "secondbrain.skill_antahkarana_gate.v1"
ACTION_TYPE = "skill_optimizer_selection_gate"


def build_skill_gate_signal(
    *,
    skill: dict[str, Any],
    gate: SkillSelectionGateResult,
    candidate: dict[str, Any] | None = None,
    rejected_buffer_path: str | None = None,
    edit_report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a deterministic stack signal from a skill selection gate."""
    skill_name = str(skill.get("name") or "unknown-skill")
    gate_payload = gate.to_dict()
    accepted = bool(gate.accepted)
    outcome = _karma_outcome(gate)
    lesson = None if accepted else _rejection_lesson(skill_name, gate)
    next_action = None if accepted else _rejection_next_action(skill_name, gate)
    summary = _signal_summary(skill_name, gate)

    return {
        "schema_version": SCHEMA_VERSION,
        "signal_type": "skill_optimizer.selection_gate",
        "skill": dict(skill),
        "candidate": dict(candidate or {}),
        "gate": gate_payload,
        "accepted": accepted,
        "outcome": outcome,
        "regret": not accepted,
        "lesson": lesson,
        "next_action": next_action,
        "summary": summary,
        "evidence": {
            "baseline_score": gate.baseline_score,
            "candidate_score": gate.candidate_score,
            "delta": gate.delta,
            "reason": gate.reason,
            "min_delta": gate.min_delta,
            "rejected_buffer_path": rejected_buffer_path,
            "edit_report": dict(edit_report or {}),
        },
    }


def record_skill_gate_with_antahkarana(
    stack: AntahkaranaStack,
    *,
    skill: dict[str, Any],
    gate: SkillSelectionGateResult,
    candidate: dict[str, Any] | None = None,
    rejected_buffer_path: str | None = None,
    edit_report: dict[str, Any] | None = None,
    trace_id: str | None = None,
) -> dict[str, Any]:
    """Record a skill optimizer gate outcome into Karma and Chitta."""
    signal = build_skill_gate_signal(
        skill=skill,
        gate=gate,
        candidate=candidate,
        rejected_buffer_path=rejected_buffer_path,
        edit_report=edit_report,
    )
    trace_id = trace_id or f"skillopt-{uuid.uuid4().hex[:12]}"
    action_id = f"skillopt-{uuid.uuid4().hex[:16]}"
    priority = 0.78 if signal["regret"] else 0.62
    guna = Guna.RAJAS if signal["regret"] else Guna.SATTVA

    karma_impulse = Impulse(
        source=LayerID.BUDDHI,
        target=LayerID.KARMA,
        kind="execute",
        payload=_karma_payload(signal, action_id=action_id),
        trace_id=trace_id,
        priority=priority,
        vritti=Vritti.PRAMANA,
        guna=guna,
    )
    karma_impression = stack.send(karma_impulse)

    chitta_impulse = Impulse(
        source=LayerID.KARMA,
        target=LayerID.CHITTA,
        kind="consolidate",
        payload=_chitta_payload(signal, action_id=action_id),
        trace_id=trace_id,
        priority=priority,
        vritti=Vritti.SMRITI,
        guna=guna,
    )
    chitta_impression = stack.send(chitta_impulse)

    impressions = [karma_impression.to_dict(), chitta_impression.to_dict()]
    sankalpa_impression = None
    if stack.get_handler(LayerID.SANKALPA) is not None:
        sankalpa_impulse = Impulse(
            source=LayerID.BUDDHI,
            target=LayerID.SANKALPA,
            kind="align",
            payload={
                "content": signal["summary"],
                "skill_name": signal["skill"].get("name"),
                "signal_type": signal["signal_type"],
            },
            trace_id=trace_id,
            priority=0.42,
            vritti=Vritti.PRAMANA,
            guna=guna,
        )
        sankalpa_impression = stack.send(sankalpa_impulse)
        impressions.append(sankalpa_impression.to_dict())

    return {
        "schema_version": SCHEMA_VERSION,
        "trace_id": trace_id,
        "karma_action_id": action_id,
        "signal": signal,
        "impressions": impressions,
        "trace": stack.get_trace(trace_id),
    }


def record_skill_gate_to_antahkarana_db(
    db_path: Path,
    *,
    skill: dict[str, Any],
    gate: SkillSelectionGateResult,
    candidate: dict[str, Any] | None = None,
    rejected_buffer_path: str | None = None,
    edit_report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a stack for ``db_path`` and record a skill gate outcome."""
    stack = build_stack(db_path=db_path)
    return record_skill_gate_with_antahkarana(
        stack,
        skill=skill,
        gate=gate,
        candidate=candidate,
        rejected_buffer_path=rejected_buffer_path,
        edit_report=edit_report,
    )


def _karma_payload(signal: dict[str, Any], *, action_id: str) -> dict[str, Any]:
    payload = {
        "action_id": action_id,
        "action_type": ACTION_TYPE,
        "input_summary": (
            f"Gate skill {signal['skill'].get('name')} with baseline "
            f"{signal['gate']['baseline_score']:.6g} and candidate "
            f"{signal['gate']['candidate_score']:.6g}."
        ),
        "output_summary": signal["summary"],
        "outcome": signal["outcome"],
        "confidence": _gate_confidence(signal),
        "regret": signal["regret"],
        "lesson": signal.get("lesson"),
        "skill": signal["skill"],
        "candidate": signal["candidate"],
        "gate": signal["gate"],
        "signal_type": signal["signal_type"],
    }
    if signal.get("next_action"):
        payload["next_action"] = signal["next_action"]
    if signal["evidence"].get("rejected_buffer_path"):
        payload["rejected_buffer_path"] = signal["evidence"]["rejected_buffer_path"]
    return payload


def _chitta_payload(signal: dict[str, Any], *, action_id: str) -> dict[str, Any]:
    return {
        "content": _memory_content(signal),
        "store_type": "procedural",
        "importance": 0.88 if signal["regret"] else 0.72,
        "action_id": action_id,
        "metadata": {
            "source": "skill_optimizer",
            "signal_type": signal["signal_type"],
            "schema_version": signal["schema_version"],
            "skill_name": signal["skill"].get("name"),
            "accepted": signal["accepted"],
            "gate_reason": signal["gate"]["reason"],
            "gate_delta": signal["gate"]["delta"],
            "rejected_buffer_path": signal["evidence"].get("rejected_buffer_path"),
            "candidate": signal["candidate"],
        },
        "effects": {
            "outcome": signal["outcome"],
            "regret": signal["regret"],
            "lesson": signal.get("lesson"),
            "next_action": signal.get("next_action"),
        },
    }


def _signal_summary(skill_name: str, gate: SkillSelectionGateResult) -> str:
    if gate.accepted:
        return (
            f"Skill optimizer accepted candidate for {skill_name}: selection score "
            f"improved by {gate.delta:.6g}."
        )
    return (
        f"Skill optimizer rejected candidate for {skill_name}: {gate.reason} "
        f"with selection delta {gate.delta:.6g}."
    )


def _memory_content(signal: dict[str, Any]) -> str:
    content = signal["summary"]
    if signal.get("lesson"):
        content += f" Lesson: {signal['lesson']}"
    if signal.get("next_action"):
        content += f" Next action: {signal['next_action']}"
    return content


def _karma_outcome(gate: SkillSelectionGateResult) -> str:
    if gate.accepted:
        return "success"
    if gate.reason == "tie_rejected":
        return "partial"
    return "failure"


def _gate_confidence(signal: dict[str, Any]) -> float:
    delta = abs(float(signal["gate"]["delta"]))
    return min(0.95, 0.72 + delta)


def _rejection_lesson(skill_name: str, gate: SkillSelectionGateResult) -> str:
    if gate.reason == "score_regressed":
        return (
            f"Do not promote the candidate for {skill_name}; its held-out score regressed. "
            "Use the rejected-edit buffer before proposing the next minibatch."
        )
    return (
        f"Do not promote the candidate for {skill_name}; strict selection rejects ties "
        "and improvements below the minimum delta."
    )


def _rejection_next_action(skill_name: str, gate: SkillSelectionGateResult) -> str:
    if gate.reason == "score_regressed":
        return (
            f"Inspect rejected edits for {skill_name}, identify the repeated failure pattern, "
            "and propose a smaller evidence-grounded edit minibatch."
        )
    return (
        f"Collect sharper held-out evidence for {skill_name} or propose edits with a clearer "
        "expected selection-score lift."
    )
