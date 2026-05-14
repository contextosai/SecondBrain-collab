"""Quality-run projection for durable self-improvement cycles."""

from __future__ import annotations

from collections import Counter
from statistics import mean
from typing import Any

from .models import QualityDimensions, QualityRunRef, QualityRunSummary, utc_now


def collect_self_improvement_runs(
    *,
    autotune_store: Any,
    limit: int = 50,
) -> list[QualityRunSummary]:
    """Return quality run summaries derived from persisted autotune cycles."""
    runs: list[QualityRunSummary] = []
    for cycle in autotune_store.list_self_improvement_cycles(limit=limit):
        cycle_id = str(cycle.get("cycle_id") or "")
        if not cycle_id:
            continue
        quality_run_id = f"self_improvement:{cycle_id}"
        targets = list(cycle.get("targets") or [])
        first_target = targets[0] if targets and isinstance(targets[0], dict) else {}
        lane = str(first_target.get("lane") or "") or None
        signal_types = sorted(
            {
                str(item.get("signal_type"))
                for item in targets
                if isinstance(item, dict) and item.get("signal_type")
            }
        )
        errors = [str(item) for item in cycle.get("errors") or []]
        status = str(cycle.get("status") or "unknown")
        result = cycle.get("result") if isinstance(cycle.get("result"), dict) else {}
        experiment_ids = list(result.get("experiment_ids") or [])
        if not experiment_ids:
            experiment_ids = list(dict(cycle.get("metadata") or {}).get("experiment_ids") or [])
        experiments = _cycle_experiments(
            autotune_store=autotune_store,
            cycle_id=cycle_id,
            experiment_ids=experiment_ids,
        )
        dry_run = bool(cycle.get("dry_run"))
        regression_flags = [f"self_improvement_error:{item}" for item in errors]
        if status in {"failed", "error", "completed_with_errors"} and not regression_flags:
            regression_flags.append(f"self_improvement:{status}")
        regression_flag_targets: dict[str, list[str]] = {
            flag: _cycle_targets(targets) for flag in regression_flags
        }
        experiment_quality = _experiment_quality(
            experiments=experiments,
            experiment_ids=experiment_ids,
            dry_run=dry_run,
        )
        regression_flags.extend(experiment_quality["regression_flags"])
        regression_flag_targets.update(experiment_quality["regression_flag_targets"])
        if experiment_quality["overall_score"] is not None:
            overall_score = float(experiment_quality["overall_score"])
        else:
            overall_score = 0.0 if regression_flags else 1.0
        runs.append(
            QualityRunSummary(
                quality_run_id=quality_run_id,
                ref=QualityRunRef(
                    quality_run_id=quality_run_id,
                    run_id=cycle_id,
                    route=lane,
                    lane=lane,
                    source_kind="self_improvement",
                ),
                status=status,
                overall_score=overall_score,
                dimensions=QualityDimensions(
                    overall_score=overall_score,
                    failure_rate=experiment_quality.get("failure_rate"),
                    blocked_rate=experiment_quality.get("blocked_rate"),
                ),
                source_kinds=["self_improvement"],
                regression_flags=regression_flags,
                signal_count=int(cycle.get("targets_found") or len(targets)),
                latest_update=str(cycle.get("finished_at") or cycle.get("started_at") or utc_now()),
                title=f"self-improvement cycle {cycle_id}",
                subtitle=", ".join(signal_types) or status,
                metadata={
                    "cycle_id": cycle_id,
                    "targets": targets,
                    "source_episode_ids": list(cycle.get("source_episode_ids") or []),
                    "ideas_seeded": cycle.get("ideas_seeded"),
                    "benchmark_candidates_seeded": result.get("benchmark_candidates_seeded"),
                    "benchmark_candidate_ids": list(result.get("benchmark_candidate_ids") or []),
                    "experiment_ids": experiment_ids,
                    "experiments": experiments,
                    "experiment_quality": experiment_quality,
                    "regression_flag_targets": regression_flag_targets,
                    "goals_registered": list(cycle.get("goals_registered") or []),
                    "runs_executed": list(cycle.get("runs_executed") or []),
                    "dry_run": dry_run,
                    "cycle_metadata": dict(cycle.get("metadata") or {}),
                },
            )
        )
    return runs


def _cycle_experiments(
    *,
    autotune_store: Any,
    cycle_id: str,
    experiment_ids: list[str],
) -> list[dict[str, Any]]:
    list_experiments = getattr(autotune_store, "list_self_improvement_experiments", None)
    if list_experiments is None:
        return []
    try:
        experiments = list(
            list_experiments(cycle_id=cycle_id, limit=max(100, len(experiment_ids) + 10))
        )
    except Exception:
        return []
    if not experiment_ids:
        return experiments
    wanted = set(str(item) for item in experiment_ids)
    return [item for item in experiments if str(item.get("experiment_id")) in wanted]


def _experiment_quality(
    *,
    experiments: list[dict[str, Any]],
    experiment_ids: list[str],
    dry_run: bool,
) -> dict[str, Any]:
    present_ids = {str(item.get("experiment_id") or "") for item in experiments}
    referenced_ids = [str(item) for item in experiment_ids if str(item)]
    missing_ids = [item for item in referenced_ids if item not in present_ids]
    missing_flags = [f"self_improvement_experiment_missing:{item}" for item in missing_ids]
    if not experiments and not missing_ids:
        return {
            "overall_score": None,
            "regression_flags": [],
            "regression_flag_targets": {},
            "missing_experiment_ids": [],
            "malformed_reward_ids": [],
            "verdict_counts": {},
            "reward_count": 0,
            "failure_rate": None,
            "blocked_rate": None,
        }
    rewards = [_experiment_score(experiment) for experiment in experiments]
    rewards.extend(0.0 for _ in missing_ids)
    verdict_counts = Counter(str(item.get("verdict") or "unknown") for item in experiments)
    flags: list[str] = []
    flag_targets: dict[str, list[str]] = {}
    for flag in missing_flags:
        _add_flag(flags=flags, flag_targets=flag_targets, flag=flag, targets={"autotune"})
    malformed_reward_ids: list[str] = []
    safety_penalties = 0
    failed = len(missing_ids)
    for experiment, score in zip(experiments, rewards, strict=False):
        experiment_id = str(experiment.get("experiment_id") or "unknown")
        verdict = str(experiment.get("verdict") or "unknown")
        targets = _experiment_targets(experiment)
        if verdict == "failed":
            failed += 1
            _add_flag(
                flags=flags,
                flag_targets=flag_targets,
                flag=f"self_improvement_experiment_failed:{experiment_id}",
                targets=targets,
            )
        elif verdict == "underpowered":
            _add_flag(
                flags=flags,
                flag_targets=flag_targets,
                flag=f"self_improvement_experiment_underpowered:{experiment_id}",
                targets=targets,
            )
        elif verdict == "inconclusive" and not dry_run:
            _add_flag(
                flags=flags,
                flag_targets=flag_targets,
                flag=f"self_improvement_experiment_inconclusive:{experiment_id}",
                targets=targets,
            )
        elif verdict == "not_run" and not dry_run:
            _add_flag(
                flags=flags,
                flag_targets=flag_targets,
                flag=f"self_improvement_experiment_not_run:{experiment_id}",
                targets=targets,
            )

        if _reward_missing_or_malformed(experiment):
            malformed_reward_ids.append(experiment_id)
            _add_flag(
                flags=flags,
                flag_targets=flag_targets,
                flag=f"self_improvement_reward_malformed:{experiment_id}",
                targets=targets,
            )

        reward = _reward_payload(experiment)
        components = reward.get("components") if isinstance(reward, dict) else {}
        safety_penalty = _float_value(dict(components or {}).get("safety_penalty"))
        regression_penalty = _float_value(dict(components or {}).get("regression_penalty"))
        if safety_penalty > 0.0:
            safety_penalties += 1
            _add_flag(
                flags=flags,
                flag_targets=flag_targets,
                flag=f"self_improvement_safety_penalty:{experiment_id}",
                targets=targets,
            )
        if regression_penalty > 0.0:
            _add_flag(
                flags=flags,
                flag_targets=flag_targets,
                flag=f"self_improvement_regression_penalty:{experiment_id}",
                targets=targets,
            )
        if score < 0.25 and not dry_run:
            _add_flag(
                flags=flags,
                flag_targets=flag_targets,
                flag=f"self_improvement_reward_low:{experiment_id}",
                targets=targets,
            )

    return {
        "overall_score": round(mean(rewards), 6),
        "min_overall_reward": round(min(rewards), 6),
        "max_overall_reward": round(max(rewards), 6),
        "reward_count": len(rewards),
        "missing_experiment_ids": missing_ids,
        "malformed_reward_ids": malformed_reward_ids,
        "verdict_counts": dict(sorted(verdict_counts.items())),
        "regression_flags": sorted(dict.fromkeys(flags)),
        "regression_flag_targets": dict(sorted(flag_targets.items())),
        "failure_rate": round(failed / len(rewards), 6),
        "blocked_rate": round(safety_penalties / len(rewards), 6),
    }


def _experiment_score(experiment: dict[str, Any]) -> float:
    reward = _reward_payload(experiment)
    value = reward.get("overall_reward") if isinstance(reward, dict) else None
    if value is None:
        metrics = experiment.get("metrics") if isinstance(experiment.get("metrics"), dict) else {}
        value = metrics.get("overall_reward") if isinstance(metrics, dict) else None
    score = _float_value(value)
    if score != 0.0 or value is not None:
        return max(0.0, min(1.0, score))
    return _verdict_score(str(experiment.get("verdict") or "unknown"))


def _reward_missing_or_malformed(experiment: dict[str, Any]) -> bool:
    metrics = experiment.get("metrics") if isinstance(experiment.get("metrics"), dict) else {}
    reward = metrics.get("reward") if isinstance(metrics, dict) else None
    value = reward.get("overall_reward") if isinstance(reward, dict) else None
    if value is None:
        value = metrics.get("overall_reward") if isinstance(metrics, dict) else None
    if value is None:
        return True
    try:
        float(value)
    except (TypeError, ValueError):
        return True
    return False


def _reward_payload(experiment: dict[str, Any]) -> dict[str, Any]:
    metrics = experiment.get("metrics") if isinstance(experiment.get("metrics"), dict) else {}
    reward = metrics.get("reward") if isinstance(metrics, dict) else {}
    return dict(reward) if isinstance(reward, dict) else {}


def _verdict_score(verdict: str) -> float:
    if verdict == "supported":
        return 1.0
    if verdict == "simulated":
        return 0.2
    if verdict == "underpowered":
        return 0.25
    if verdict == "inconclusive":
        return 0.5
    return 0.0


def _add_flag(
    *,
    flags: list[str],
    flag_targets: dict[str, list[str]],
    flag: str,
    targets: set[str],
) -> None:
    flags.append(flag)
    flag_targets[flag] = sorted(targets or {"autotune"})


def _cycle_targets(targets: list[Any]) -> list[str]:
    surfaces = {"autotune"}
    for target in targets:
        if not isinstance(target, dict):
            continue
        surfaces.update(_lane_targets(str(target.get("lane") or "")))
    return sorted(surfaces)


def _experiment_targets(experiment: dict[str, Any]) -> set[str]:
    return {"autotune", *_lane_targets(str(experiment.get("lane") or ""))}


def _lane_targets(lane: str) -> set[str]:
    lane = lane.strip()
    targets = {lane} if lane else set()
    if lane in {"repl_prompt", "chat", "prompt"}:
        targets.add("chat")
    if lane in {"vault_retrieval", "retrieval", "grounded"}:
        targets.add("retrieval")
    return targets


def _float_value(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


__all__ = ["collect_self_improvement_runs"]
