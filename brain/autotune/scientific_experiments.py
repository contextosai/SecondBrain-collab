"""Scientific experiment records for self-improvement cycles."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Any

from brain.autotune.self_improve import ImprovementTarget
from brain.autotune.self_improvement_rewards import build_self_improvement_reward


def persist_scientific_experiments(
    *,
    store: Any,
    result: Any,
    targets: list[ImprovementTarget],
    pack: str,
    pin_lane: str | None,
) -> list[dict[str, Any]]:
    """Persist per-target experiment records when the store supports them."""
    save_many = getattr(store, "save_self_improvement_experiments", None)
    if save_many is None:
        return []
    experiments = build_scientific_experiments(
        result=result,
        targets=targets,
        pack=pack,
        pin_lane=pin_lane,
    )
    if not experiments:
        return []
    return list(save_many(experiments))


def build_scientific_experiments(
    *,
    result: Any,
    targets: list[ImprovementTarget],
    pack: str,
    pin_lane: str | None,
) -> list[dict[str, Any]]:
    """Build stable experiment payloads from a self-improvement cycle result."""
    now = _now()
    runs = list(getattr(result, "runs_executed", []) or [])
    runs_by_target = _runs_by_target(runs)
    runs_by_lane = _runs_by_lane(runs)
    target_lane_counts = Counter(target.lane for target in targets)
    experiments: list[dict[str, Any]] = []
    for index, target in enumerate(targets):
        run = runs_by_target.get(_target_key(target))
        if run is None and target_lane_counts[target.lane] == 1:
            run = runs_by_lane.get(target.lane)
        trial_runs = _trial_runs(run)
        target_plan = run.get("target_plan") if isinstance(run, dict) else {}
        if not isinstance(target_plan, dict):
            target_plan = {}
        verdict = _verdict(result=result, run=run)
        status = _status(result=result, run=run, verdict=verdict)
        experiment_id = f"siexp-{result.cycle_id}-{index + 1:02d}-{_slug(target.lane)}"
        experiments.append(
            {
                "experiment_id": experiment_id,
                "cycle_id": result.cycle_id,
                "created_at": getattr(result, "started_at", None).isoformat()
                if getattr(result, "started_at", None)
                else now,
                "updated_at": getattr(result, "finished_at", None).isoformat()
                if getattr(result, "finished_at", None)
                else now,
                "status": status,
                "verdict": verdict,
                "lane": target.lane,
                "signal_type": target.signal_type,
                "domain": target.domain,
                "hypothesis": _hypothesis(target),
                "intervention": _intervention_payload(
                    target=target,
                    run=run,
                    target_plan=target_plan,
                    pack=pack,
                    pin_lane=pin_lane,
                ),
                "source_evidence": {
                    "priority": target.priority,
                    "rationale": target.rationale,
                    "target_evidence": dict(target.evidence),
                    "related_goal_id": target.related_goal_id,
                },
                "control": _control_payload(run),
                "trial_runs": trial_runs,
                "confirmation_runs": _confirmation_runs(run),
                "metrics": _metrics_payload(run=run, result=result),
                "links": {
                    "goals_registered": list(getattr(result, "goals_registered", []) or []),
                    "benchmark_candidate_ids": list(
                        getattr(result, "benchmark_candidate_ids", []) or []
                    ),
                    "source_candidate_ids": list(target_plan.get("source_candidate_ids") or []),
                    "source_replay_case_ids": list(target_plan.get("source_replay_case_ids") or []),
                    "source_episode_ids": list(target_plan.get("source_episode_ids") or []),
                    "runs_executed_count": len(getattr(result, "runs_executed", []) or []),
                },
                "metadata": {
                    "dry_run": bool(getattr(result, "dry_run", False)),
                    "target_index": index,
                    "cycle_errors": list(getattr(result, "errors", []) or []),
                    "cognitive_outcome": dict(getattr(result, "cognitive_outcome", {}) or {}),
                    "source_closure": _source_closure(run),
                },
            }
        )
    return experiments


def _runs_by_lane(runs: list[Any]) -> dict[str, dict[str, Any]]:
    by_lane: dict[str, dict[str, Any]] = {}
    for run in runs:
        if not isinstance(run, dict):
            continue
        lane = str(run.get("lane") or "").strip()
        if lane and lane not in by_lane:
            by_lane[lane] = run
    return by_lane


def _runs_by_target(runs: list[Any]) -> dict[str, dict[str, Any]]:
    by_target: dict[str, dict[str, Any]] = {}
    for run in runs:
        if not isinstance(run, dict):
            continue
        key = str(run.get("target_key") or "").strip()
        if key and key not in by_target:
            by_target[key] = run
    return by_target


def _trial_runs(run: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(run, dict):
        return []
    return [
        {
            "lane": run.get("lane"),
            "status": run.get("status"),
            "runs": int(run.get("runs") or 0),
            "promoted": int(run.get("promoted") or 0),
            "reverted": int(run.get("reverted") or 0),
            "failed": int(run.get("failed") or 0),
            "signal_type": run.get("signal_type"),
            "scientific_evidence": list(run.get("scientific_evidence") or []),
            "run_evidence": _dict_list(run.get("run_evidence")),
            "promotion_gates": _dict_list(run.get("promotion_gates")),
            "target_plan": dict(run.get("target_plan") or {}),
            "replay_obligations": dict(run.get("replay_obligations") or {}),
        }
    ]


def _confirmation_runs(run: dict[str, Any] | None) -> list[dict[str, Any]]:
    confirmations: list[dict[str, Any]] = []
    if not isinstance(run, dict):
        return confirmations
    for evidence in run.get("scientific_evidence") or []:
        if not isinstance(evidence, dict):
            continue
        confirmations.append(
            {
                "promotion_ready": bool(evidence.get("promotion_ready")),
                "paired_case_count": evidence.get("paired_case_count"),
                "lower_confidence_bound": evidence.get("lower_confidence_bound"),
                "reasons": list(evidence.get("reasons") or []),
            }
        )
    return confirmations


def _intervention_payload(
    *,
    target: ImprovementTarget,
    run: dict[str, Any] | None,
    target_plan: dict[str, Any],
    pack: str,
    pin_lane: str | None,
) -> dict[str, Any]:
    run_evidence = _dict_list(run.get("run_evidence")) if isinstance(run, dict) else []
    files_touched = sorted(
        {
            str(path)
            for evidence in run_evidence
            for path in evidence.get("files_touched", []) or []
            if str(path).strip()
        }
    )
    candidate_commits = [
        str(evidence.get("candidate_commit"))
        for evidence in run_evidence
        if str(evidence.get("candidate_commit") or "").strip()
    ]
    models = sorted(
        {
            str(evidence.get("model"))
            for evidence in run_evidence
            if str(evidence.get("model") or "").strip()
        }
    )
    mutation_strategies = sorted(
        {
            str(evidence.get("mutation_strategy"))
            for evidence in run_evidence
            if str(evidence.get("mutation_strategy") or "").strip()
        }
    )
    diff_summary = [
        item for evidence in run_evidence for item in evidence.get("diff_summary", []) or [] if item
    ]
    return {
        "suggested_mutation": target.suggested_mutation,
        "pack": target_plan.get("required_pack") or pack,
        "requested_pack": pack,
        "confirmation_pack": target_plan.get("confirmation_pack"),
        "pin_lane": pin_lane,
        "idea_hint": run.get("idea_hint") if isinstance(run, dict) else None,
        "best_strategy": run.get("best_strategy") if isinstance(run, dict) else None,
        "target_plan": target_plan,
        "candidate_commits": candidate_commits,
        "files_touched": files_touched,
        "diff_summary": diff_summary,
        "models": models,
        "mutation_strategies": mutation_strategies,
        "token_usage": sum(
            int(evidence.get("token_usage") or 0)
            for evidence in run_evidence
            if isinstance(evidence.get("token_usage"), int | float)
        ),
    }


def _control_payload(run: dict[str, Any] | None) -> dict[str, Any]:
    evidence = _selected_evidence(run)
    if not evidence:
        return {}
    return {
        "baseline_primary_value": evidence.get("baseline_primary_value"),
        "metric_name": evidence.get("metric_name"),
        "metric_direction": evidence.get("metric_direction"),
        "min_paired_cases": evidence.get("min_paired_cases"),
        "confidence_level": evidence.get("confidence_level"),
    }


def _metrics_payload(*, run: dict[str, Any] | None, result: Any) -> dict[str, Any]:
    evidence = _selected_evidence(run)
    reward = build_self_improvement_reward(
        run=run,
        result=result,
        scientific_evidence=evidence,
    )
    payload: dict[str, Any] = {
        "cycle_targets_found": int(getattr(result, "targets_found", 0) or 0),
        "cycle_ideas_seeded": int(getattr(result, "ideas_seeded", 0) or 0),
        "cycle_goals_advanced": int(getattr(result, "goals_advanced", 0) or 0),
        "overall_reward": reward["overall_reward"],
        "reward": reward,
    }
    if isinstance(run, dict):
        payload.update(
            {
                "run_count": int(run.get("runs") or 0),
                "promoted_count": int(run.get("promoted") or 0),
                "reverted_count": int(run.get("reverted") or 0),
                "failed_count": int(run.get("failed") or 0),
            }
        )
    if evidence:
        payload.update(
            {
                "candidate_primary_value": evidence.get("candidate_primary_value"),
                "primary_delta": evidence.get("primary_delta"),
                "paired_case_count": evidence.get("paired_case_count"),
                "case_win_count": evidence.get("case_win_count"),
                "case_loss_count": evidence.get("case_loss_count"),
                "mean_case_delta": evidence.get("mean_case_delta"),
                "lower_confidence_bound": evidence.get("lower_confidence_bound"),
                "promotion_ready": bool(evidence.get("promotion_ready")),
            }
        )
    return payload


def _selected_evidence(run: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(run, dict):
        return {}
    evidence_items = [
        item for item in run.get("scientific_evidence") or [] if isinstance(item, dict)
    ]
    if not evidence_items:
        return {}
    gate_cleared_ids = _gate_cleared_run_ids(run)
    for evidence in evidence_items:
        run_id = str(evidence.get("run_id") or "")
        if run_id and run_id in gate_cleared_ids:
            return evidence
    return max(evidence_items, key=_evidence_score)


def _gate_cleared_run_ids(run: dict[str, Any]) -> set[str]:
    ids: set[str] = set()
    for item in run.get("run_evidence") or []:
        if not isinstance(item, dict):
            continue
        gate = item.get("promotion_gate")
        if not isinstance(gate, dict) or not bool(gate.get("allowed")):
            continue
        run_id = str(item.get("run_id") or "")
        if run_id:
            ids.add(run_id)
    return ids


def _evidence_score(evidence: dict[str, Any]) -> tuple[int, float, float, int]:
    return (
        1 if bool(evidence.get("promotion_ready")) else 0,
        _float_value(evidence.get("lower_confidence_bound")),
        _float_value(evidence.get("primary_delta")),
        int(evidence.get("paired_case_count") or 0),
    )


def _float_value(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _dict_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [dict(item) for item in value if isinstance(item, dict)]


def _verdict(*, result: Any, run: dict[str, Any] | None) -> str:
    if bool(getattr(result, "dry_run", False)):
        return "simulated"
    if not isinstance(run, dict):
        return "not_run"
    if int(run.get("promoted") or 0) > 0:
        return "supported"
    if run.get("status") == "error" or int(run.get("failed") or 0) > 0:
        return "failed"
    evidence = _selected_evidence(run)
    if evidence and not bool(evidence.get("promotion_ready")):
        return "underpowered"
    return "inconclusive"


def _status(*, result: Any, run: dict[str, Any] | None, verdict: str) -> str:
    if bool(getattr(result, "dry_run", False)):
        return "planned"
    if not isinstance(run, dict):
        return "not_run"
    if verdict == "supported":
        return "completed"
    if verdict in {"failed", "underpowered"}:
        return "completed_with_findings"
    return "completed"


def _source_closure(run: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(run, dict):
        return {"decision": "not_run"}
    plan = run.get("target_plan") if isinstance(run.get("target_plan"), dict) else {}
    has_sources = any(
        plan.get(key)
        for key in ("source_candidate_ids", "source_replay_case_ids", "source_episode_ids")
    )
    if not has_sources:
        return {"decision": "no_source_pressure"}
    if int(run.get("promoted") or 0) > 0:
        return {"decision": "source_fixed", "target_plan": plan}
    if run.get("status") == "error":
        return {"decision": "escalated", "target_plan": plan}
    return {"decision": "still_open", "target_plan": plan}


def _hypothesis(target: ImprovementTarget) -> str:
    mutation = target.suggested_mutation or "mutation"
    return (
        f"If the {target.lane} lane applies a {mutation} intervention for "
        f"{target.signal_type}:{target.domain}, then the measured target pressure should drop "
        "without violating promotion evidence gates."
    )


def _slug(value: str) -> str:
    return "".join(ch if ch.isalnum() else "_" for ch in value.lower()).strip("_") or "lane"


def _target_key(target: ImprovementTarget) -> str:
    return "|".join([target.lane, target.signal_type, target.domain])


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


__all__ = ["build_scientific_experiments", "persist_scientific_experiments"]
