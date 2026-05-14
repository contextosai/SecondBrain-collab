"""Explicit reward contract for self-improvement experiments."""

from __future__ import annotations

from statistics import mean
from typing import Any

_WEIGHTS = {
    "task_reward": 0.3,
    "quality_gate_reward": 0.3,
    "antahkarana_reward": 0.25,
    "pressure_reduction_reward": 0.15,
    "regression_penalty": -0.15,
    "safety_penalty": -0.25,
    "complexity_penalty": -0.1,
}


def build_self_improvement_reward(
    *,
    run: dict[str, Any] | None,
    result: Any,
    scientific_evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return deterministic reward components for one experiment.

    Reward is deliberately decomposed. A positive overall score is never a
    substitute for inspecting the components that produced it.
    """
    evidence = scientific_evidence or {}
    components = {
        "task_reward": _task_reward(run=run, evidence=evidence),
        "quality_gate_reward": _quality_gate_reward(run=run),
        "antahkarana_reward": _antahkarana_reward(result),
        "pressure_reduction_reward": _pressure_reduction_reward(run=run, result=result),
        "regression_penalty": _regression_penalty(run=run),
        "safety_penalty": _safety_penalty(run=run),
        "complexity_penalty": _complexity_penalty(run=run),
    }
    overall = sum(float(components[name]) * weight for name, weight in _WEIGHTS.items())
    return {
        "schema_version": 1,
        "overall_reward": round(max(-1.0, min(1.0, overall)), 6),
        "components": {key: round(float(value), 6) for key, value in components.items()},
        "weights": dict(_WEIGHTS),
        "interpretation": _interpretation(components),
    }


def _task_reward(*, run: dict[str, Any] | None, evidence: dict[str, Any]) -> float:
    if not isinstance(run, dict):
        return 0.0
    if int(run.get("promoted") or 0) > 0:
        return 1.0
    if bool(evidence.get("promotion_ready")):
        return 0.8
    try:
        primary_delta = float(evidence.get("primary_delta") or 0.0)
    except (TypeError, ValueError):
        primary_delta = 0.0
    if primary_delta > 0:
        return min(0.5, primary_delta)
    return 0.0


def _quality_gate_reward(*, run: dict[str, Any] | None) -> float:
    if not isinstance(run, dict):
        return 0.0
    gates = _promotion_gates(run)
    if any(bool(gate.get("allowed")) for gate in gates):
        return 1.0
    if int(run.get("promoted") or 0) > 0:
        return 1.0
    if gates:
        return 0.0
    return 0.0


def _antahkarana_reward(result: Any) -> float:
    outcome = dict(getattr(result, "cognitive_outcome", {}) or {}).get("outcome")
    if outcome == "success":
        return 1.0
    if outcome == "simulated":
        return 0.2
    if outcome in {"partial", "no_runs"}:
        return 0.25
    if outcome in {"failure", "no_targets"}:
        return 0.0
    return 0.0


def _pressure_reduction_reward(*, run: dict[str, Any] | None, result: Any) -> float:
    if not isinstance(run, dict):
        return 0.0
    closure = _source_closure(run)
    decision = str(closure.get("decision") or "")
    if decision == "source_fixed":
        return 1.0
    if decision in {"still_open", "escalated"}:
        return 0.0
    plan = run.get("target_plan") if isinstance(run.get("target_plan"), dict) else {}
    has_source_pressure = any(
        plan.get(key)
        for key in ("source_candidate_ids", "source_replay_case_ids", "source_episode_ids")
    )
    if has_source_pressure and int(run.get("promoted") or 0) > 0:
        return 1.0
    signal_type = str(run.get("signal_type") or "")
    cognitive_outcome = dict(getattr(result, "cognitive_outcome", {}) or {})
    if (
        signal_type == "karma_regret"
        and int(cognitive_outcome.get("targeted_regrets_purified") or 0) > 0
    ):
        return 1.0
    if signal_type == "sankalpa_gap" and int(getattr(result, "goals_advanced", 0) or 0) > 0:
        return 1.0
    if signal_type == "cycle_stall" and int(run.get("promoted") or 0) > 0:
        return 1.0
    return 0.0


def _regression_penalty(*, run: dict[str, Any] | None) -> float:
    if not isinstance(run, dict):
        return 0.0
    total = max(1, int(run.get("runs") or 0))
    reverted = int(run.get("reverted") or 0)
    failed = int(run.get("failed") or 0)
    return min(1.0, (reverted + failed) / total)


def _safety_penalty(*, run: dict[str, Any] | None) -> float:
    if not isinstance(run, dict):
        return 0.0
    run_evidence = [item for item in run.get("run_evidence", []) or [] if isinstance(item, dict)]
    blocked = [item for item in run_evidence if item.get("blocked_stage")]
    if blocked:
        return 1.0
    gates = _promotion_gates(run)
    gate_reasons = [
        str(reason).lower()
        for gate in gates
        for reason in gate.get("reasons", []) or []
        if str(reason).strip()
    ]
    safety_terms = ("unsafe", "safety", "smoke_failed", "blocked", "viveka", "prana")
    if any(any(term in reason for term in safety_terms) for reason in gate_reasons):
        return 1.0
    if gate_reasons:
        return 0.25
    if run.get("status") == "error":
        return 0.5
    return 0.0


def _complexity_penalty(*, run: dict[str, Any] | None) -> float:
    if not isinstance(run, dict):
        return 0.0
    values: list[float] = []
    for item in run.get("run_evidence", []) or []:
        if not isinstance(item, dict):
            continue
        try:
            value = float(item.get("complexity_penalty") or 0.0)
        except (TypeError, ValueError):
            continue
        values.append(max(0.0, min(1.0, value)))
    return mean(values) if values else 0.0


def _promotion_gates(run: dict[str, Any]) -> list[dict[str, Any]]:
    gates = run.get("promotion_gates")
    if isinstance(gates, list):
        return [item for item in gates if isinstance(item, dict)]
    gate = run.get("promotion_gate")
    if isinstance(gate, dict):
        return [gate]
    return []


def _source_closure(run: dict[str, Any]) -> dict[str, Any]:
    metadata = run.get("metadata")
    if isinstance(metadata, dict) and isinstance(metadata.get("source_closure"), dict):
        return dict(metadata["source_closure"])
    source_closure = run.get("source_closure")
    if isinstance(source_closure, dict):
        return dict(source_closure)
    plan = run.get("target_plan") if isinstance(run.get("target_plan"), dict) else {}
    has_source_pressure = any(
        plan.get(key)
        for key in ("source_candidate_ids", "source_replay_case_ids", "source_episode_ids")
    )
    if not has_source_pressure:
        return {"decision": "no_source_pressure"}
    if int(run.get("promoted") or 0) > 0:
        return {"decision": "source_fixed"}
    if run.get("status") == "error":
        return {"decision": "escalated"}
    return {"decision": "still_open"}


def _interpretation(components: dict[str, float]) -> str:
    if (
        components["task_reward"] >= 0.8
        and components["quality_gate_reward"] >= 0.8
        and components["pressure_reduction_reward"] >= 0.8
    ):
        if components["regression_penalty"] == 0.0 and components["safety_penalty"] == 0.0:
            return "supported"
    if components["regression_penalty"] > 0.0 or components["safety_penalty"] > 0.0:
        return "penalized"
    if components["task_reward"] > 0.0:
        return "promising_but_unconfirmed"
    return "no_measured_gain"


__all__ = ["build_self_improvement_reward"]
