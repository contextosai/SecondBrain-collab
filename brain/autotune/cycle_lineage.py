"""Persistence helpers for autotune self-improvement cycle lineage."""

from __future__ import annotations

import logging
from typing import Any

from brain.autotune.self_improve import ImprovementTarget

log = logging.getLogger(__name__)


def persist_cycle_lineage(
    *,
    store: Any,
    result: Any,
    targets: list[ImprovementTarget],
    pack: str,
    pin_lane: str | None,
    max_lanes: int,
) -> None:
    """Persist one self-improvement cycle when the store supports it."""
    save_cycle = getattr(store, "save_self_improvement_cycle", None)
    if save_cycle is None:
        return
    target_payloads = [_target_payload(target) for target in targets]
    status = _cycle_status(result)
    target_plans = _target_execution_plans(result)
    try:
        save_cycle(
            {
                "cycle_id": result.cycle_id,
                "created_at": result.started_at.isoformat(),
                "started_at": result.started_at.isoformat(),
                "finished_at": result.finished_at.isoformat() if result.finished_at else None,
                "status": status,
                "dry_run": result.dry_run,
                "targets_found": result.targets_found,
                "ideas_seeded": result.ideas_seeded,
                "goals_registered": result.goals_registered,
                "experiment_ids": list(getattr(result, "experiment_ids", []) or []),
                "runs_executed": result.runs_executed,
                "targets": target_payloads,
                "source_episode_ids": _source_episode_ids(target_payloads),
                "errors": result.errors,
                "result": result.to_dict(),
                "metadata": {
                    "pack": pack,
                    "pin_lane": pin_lane,
                    "max_lanes": max_lanes,
                    "selected_target_count": len(target_payloads),
                    "experiment_ids": list(getattr(result, "experiment_ids", []) or []),
                    "target_execution_plans": target_plans,
                    "pressure_before": _pressure_before(result),
                    "pressure_after": _pressure_after(result),
                },
            }
        )
    except Exception as exc:  # noqa: BLE001 - lineage should not break the cycle
        log.warning("orchestrator: failed to persist self-improvement cycle: %s", exc)


def _target_payload(target: ImprovementTarget) -> dict[str, Any]:
    return {
        "lane": target.lane,
        "signal_type": target.signal_type,
        "domain": target.domain,
        "priority": target.priority,
        "rationale": target.rationale,
        "suggested_mutation": target.suggested_mutation,
        "evidence": dict(target.evidence),
        "related_goal_id": target.related_goal_id,
    }


def _source_episode_ids(target_payloads: list[dict[str, Any]]) -> list[str]:
    episode_ids: list[str] = []
    for payload in target_payloads:
        evidence = payload.get("evidence") if isinstance(payload, dict) else {}
        if not isinstance(evidence, dict):
            continue
        for key in ("latest_episode_id", "episode_id", "source_episode_id"):
            value = str(evidence.get(key) or "").strip()
            if value:
                episode_ids.append(value)
        values = evidence.get("source_episode_ids")
        if isinstance(values, list):
            episode_ids.extend(str(value).strip() for value in values if str(value).strip())
    return sorted(dict.fromkeys(episode_ids))


def _target_execution_plans(result: Any) -> list[dict[str, Any]]:
    plans: list[dict[str, Any]] = []
    for run in getattr(result, "runs_executed", []) or []:
        if not isinstance(run, dict):
            continue
        plan = run.get("target_plan")
        if isinstance(plan, dict):
            plans.append(dict(plan))
    return plans


def _cycle_status(result: Any) -> str:
    if bool(getattr(result, "dry_run", False)):
        return "dry_run"
    if getattr(result, "errors", None):
        return "failed"
    runs = [run for run in getattr(result, "runs_executed", []) or [] if isinstance(run, dict)]
    if not runs:
        return "no_effect"
    if any(_run_invalid(run) for run in runs):
        return "invalid"
    if any(run.get("status") == "error" or int(run.get("failed") or 0) > 0 for run in runs):
        return "failed"
    blocked = any(_run_blocked(run) for run in runs)
    promoted = sum(int(run.get("promoted") or 0) for run in runs)
    has_sources = any(_run_has_sources(run) for run in runs)
    if blocked:
        return "blocked"
    if promoted > 0:
        return "success"
    if has_sources:
        return "partial"
    return "no_effect"


def _run_blocked(run: dict[str, Any]) -> bool:
    for gate in run.get("promotion_gates") or []:
        if isinstance(gate, dict) and bool(gate.get("reasons")):
            return True
    for evidence in run.get("run_evidence") or []:
        if isinstance(evidence, dict) and evidence.get("blocked_stage"):
            return True
    return False


def _run_invalid(run: dict[str, Any]) -> bool:
    obligations = run.get("replay_obligations")
    if not isinstance(obligations, dict):
        return False
    for result in obligations.get("replay_results") or []:
        if isinstance(result, dict) and result.get("status") == "not_runnable":
            return True
        nested = result.get("result") if isinstance(result, dict) else None
        if isinstance(nested, dict) and nested.get("status") == "not_runnable":
            return True
    return False


def _run_has_sources(run: dict[str, Any]) -> bool:
    plan = run.get("target_plan")
    if not isinstance(plan, dict):
        return False
    return any(
        plan.get(key)
        for key in ("source_candidate_ids", "source_replay_case_ids", "source_episode_ids")
    )


def _pressure_before(result: Any) -> dict[str, Any]:
    sources = {"candidate_ids": [], "replay_case_ids": [], "episode_ids": []}
    for run in getattr(result, "runs_executed", []) or []:
        if not isinstance(run, dict):
            continue
        plan = run.get("target_plan")
        if not isinstance(plan, dict):
            continue
        sources["candidate_ids"].extend(plan.get("source_candidate_ids") or [])
        sources["replay_case_ids"].extend(plan.get("source_replay_case_ids") or [])
        sources["episode_ids"].extend(plan.get("source_episode_ids") or [])
    return {
        key: sorted(dict.fromkeys(str(item) for item in values if str(item)))
        for key, values in sources.items()
    }


def _pressure_after(result: Any) -> dict[str, Any]:
    fixed_candidates: list[str] = []
    still_open_candidates: list[str] = []
    for run in getattr(result, "runs_executed", []) or []:
        if not isinstance(run, dict):
            continue
        plan = run.get("target_plan") if isinstance(run.get("target_plan"), dict) else {}
        candidate_ids = [str(item) for item in plan.get("source_candidate_ids", []) if str(item)]
        if int(run.get("promoted") or 0) > 0:
            fixed_candidates.extend(candidate_ids)
        else:
            still_open_candidates.extend(candidate_ids)
    return {
        "fixed_candidate_ids": sorted(dict.fromkeys(fixed_candidates)),
        "open_candidate_ids": sorted(dict.fromkeys(still_open_candidates)),
    }


__all__ = ["persist_cycle_lineage"]
