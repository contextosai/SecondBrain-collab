"""Antahkarana outcome recording for self-improvement cycles."""

from __future__ import annotations

import logging
import sqlite3
from typing import Any

from brain.antahkarana.contracts import Impulse, LayerID
from brain.autotune.self_improve import ImprovementTarget

log = logging.getLogger(__name__)

_CYCLE_ACTION_TYPE = "autotune_self_improvement_cycle"


def record_cycle_outcome(
    *,
    runner: Any,
    result: Any,
    targets: list[ImprovementTarget],
    pack: str,
    pin_lane: str | None,
) -> dict[str, Any]:
    """Record one self-improvement cycle as aggregate cognitive evidence."""
    stack = getattr(runner, "antahkarana", None)
    if stack is None or not hasattr(stack, "send"):
        return {}

    outcome = _cycle_outcome(result)
    promoted = _promoted_count(result)
    regret = outcome in {"failure", "partial"}
    lesson = _cycle_lesson(result=result, outcome=outcome, promoted=promoted)
    trace_id = f"self_improvement:{result.cycle_id}"
    target_payloads = [_target_payload(target) for target in targets]
    benchmark_candidate_ids = list(getattr(result, "benchmark_candidate_ids", []) or [])
    purified_count = _purify_targeted_karma_regrets(stack=stack, targets=targets) if promoted else 0
    summary = _cycle_summary(
        result=result,
        outcome=outcome,
        promoted=promoted,
        purified_count=purified_count,
    )

    payload = {
        "action_id": trace_id,
        "action_type": _CYCLE_ACTION_TYPE,
        "input_summary": _target_summary(targets),
        "output_summary": summary,
        "outcome": outcome,
        "confidence": _cycle_confidence(outcome=outcome, promoted=promoted),
        "lesson": lesson,
        "regret": regret,
        "goal_id": result.goals_registered[0] if result.goals_registered else None,
        "next_action": lesson if regret else None,
        "metadata": {
            "cycle_id": result.cycle_id,
            "pack": pack,
            "pin_lane": pin_lane,
            "targets": target_payloads,
            "runs_executed": list(result.runs_executed),
            "benchmark_candidate_ids": benchmark_candidate_ids,
            "targeted_regrets_purified": purified_count,
        },
    }

    recorded: dict[str, Any] = {
        "outcome": outcome,
        "regret": regret,
        "promoted": promoted,
        "targeted_regrets_purified": purified_count,
    }
    try:
        karma = _send(
            stack=stack,
            source=LayerID.BUDDHI,
            target=LayerID.KARMA,
            kind="execute",
            payload=payload,
            trace_id=trace_id,
            priority=0.75,
            ctx=getattr(runner, "kernel_ctx", None),
        )
        if karma:
            recorded["karma"] = karma
    except Exception as exc:  # noqa: BLE001 - outcome telemetry must not break the cycle
        log.warning("cycle_outcomes: karma recording failed for cycle=%s: %s", result.cycle_id, exc)

    try:
        chitta = _send(
            stack=stack,
            source=LayerID.KARMA,
            target=LayerID.CHITTA,
            kind="consolidate",
            payload={
                "store_type": "procedural",
                "content": summary,
                "importance": 0.85 if promoted else 0.65,
                "metadata": {
                    "source": "self_improvement_cycle",
                    "cycle_id": result.cycle_id,
                    "outcome": outcome,
                    "promoted": promoted,
                    "targeted_regrets_purified": purified_count,
                    "targets": target_payloads,
                    "runs_executed": list(result.runs_executed),
                    "benchmark_candidate_ids": benchmark_candidate_ids,
                },
            },
            trace_id=trace_id,
            priority=0.65,
            ctx=getattr(runner, "kernel_ctx", None),
        )
        if chitta:
            recorded["chitta"] = chitta
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "cycle_outcomes: chitta recording failed for cycle=%s: %s", result.cycle_id, exc
        )

    try:
        atman = _send(
            stack=stack,
            source=LayerID.ATMAN,
            target=LayerID.ATMAN,
            kind="reflect",
            payload={
                "trace_id": trace_id,
                "cycle_id": result.cycle_id,
                "outcome": outcome,
                "promoted": promoted,
                "targeted_regrets_purified": purified_count,
            },
            trace_id=trace_id,
            priority=0.55,
            ctx=getattr(runner, "kernel_ctx", None),
        )
        if atman:
            recorded["atman_reflection"] = atman.get("residue", {})
    except Exception as exc:  # noqa: BLE001
        log.debug("cycle_outcomes: atman reflection failed for cycle=%s: %s", result.cycle_id, exc)

    return recorded


def _cycle_outcome(result: Any) -> str:
    if result.dry_run:
        return "simulated"
    if result.targets_found <= 0:
        return "no_targets"
    promoted = _promoted_count(result)
    if promoted:
        return "success"
    if result.errors:
        return "failure"
    if not result.runs_executed:
        return "no_runs"
    return "partial"


def _promoted_count(result: Any) -> int:
    total = 0
    for run in result.runs_executed:
        if not isinstance(run, dict):
            continue
        total += int(run.get("promoted") or 0)
        if run.get("status") == "improved" and not run.get("promoted"):
            total += 1
    return total


def _cycle_lesson(*, result: Any, outcome: str, promoted: int) -> str:
    if outcome == "success":
        return f"Self-improvement cycle promoted {promoted} run(s)."
    if outcome == "simulated":
        return "Self-improvement cycle was simulated; no runtime outcome was claimed."
    if outcome == "no_targets":
        return "Self-improvement scan found no actionable targets."
    if outcome == "no_runs":
        return "Self-improvement cycle found targets but no lane was executed."
    if result.errors:
        return "Self-improvement cycle hit errors: " + "; ".join(map(str, result.errors[:3]))
    return "Self-improvement cycle found targets but promoted no runs; revisit ideas or coverage."


def _cycle_confidence(*, outcome: str, promoted: int) -> float:
    if outcome == "success":
        return min(0.95, 0.7 + promoted * 0.05)
    if outcome == "simulated":
        return 0.5
    if outcome in {"no_targets", "no_runs"}:
        return 0.6
    if outcome == "failure":
        return 0.25
    return 0.35


def _cycle_summary(
    *,
    result: Any,
    outcome: str,
    promoted: int,
    purified_count: int,
) -> str:
    return (
        f"Self-improvement cycle {result.cycle_id} outcome={outcome}: "
        f"targets={result.targets_found}, ideas={result.ideas_seeded}, "
        f"benchmark_candidates={getattr(result, 'benchmark_candidates_seeded', 0)}, "
        f"runs={len(result.runs_executed)}, promoted={promoted}, "
        f"goals_advanced={result.goals_advanced}, "
        f"targeted_regrets_purified={purified_count}, errors={len(result.errors)}"
    )


def _target_summary(targets: list[ImprovementTarget]) -> str:
    if not targets:
        return "no targets"
    parts = [f"{target.signal_type}:{target.domain}->{target.lane}" for target in targets[:6]]
    if len(targets) > 6:
        parts.append(f"+{len(targets) - 6} more")
    return "; ".join(parts)


def _target_payload(target: ImprovementTarget) -> dict[str, Any]:
    return {
        "lane": target.lane,
        "signal_type": target.signal_type,
        "domain": target.domain,
        "priority": target.priority,
        "evidence": dict(target.evidence),
    }


def _purify_targeted_karma_regrets(*, stack: Any, targets: list[ImprovementTarget]) -> int:
    action_types = sorted(
        {
            target.domain
            for target in targets
            if target.signal_type == "karma_regret" and str(target.domain).strip()
        }
    )
    if not action_types:
        return 0
    karma = stack.get_handler(LayerID.KARMA) if hasattr(stack, "get_handler") else None
    if karma is not None and hasattr(karma, "purify_regrets_for_action_type"):
        return sum(
            int(karma.purify_regrets_for_action_type(action_type)) for action_type in action_types
        )
    db_path = getattr(stack, "db_path", None)
    if not db_path:
        return 0
    purified = 0
    with sqlite3.connect(str(db_path)) as conn:
        for action_type in action_types:
            cur = conn.execute(
                """
                UPDATE karma_ledger
                SET purified = 1
                WHERE regret = 1
                  AND COALESCE(purified, 0) = 0
                  AND action_type = ?
                """,
                (action_type,),
            )
            purified += int(cur.rowcount or 0)
        conn.commit()
    return purified


def _send(
    *,
    stack: Any,
    source: LayerID,
    target: LayerID,
    kind: str,
    payload: dict[str, Any],
    trace_id: str,
    priority: float,
    ctx: Any,
) -> dict[str, Any]:
    handler = stack.get_handler(target) if hasattr(stack, "get_handler") else None
    if handler is None:
        return {}
    impression = stack.send(
        Impulse(
            source=source,
            target=target,
            kind=kind,
            payload=payload,
            trace_id=trace_id,
            priority=priority,
        ),
        ctx=ctx,
    )
    layer = getattr(getattr(impression, "layer", None), "value", None)
    outcome = getattr(impression, "outcome", None)
    if not isinstance(layer, str) or not isinstance(outcome, str):
        return {}
    confidence = getattr(impression, "confidence", 0.0)
    try:
        confidence_value = float(confidence)
    except (TypeError, ValueError):
        confidence_value = 0.0
    return {
        "layer": layer,
        "outcome": outcome,
        "confidence": confidence_value,
        "residue": _json_safe(getattr(impression, "residue", {})),
    }


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    if isinstance(value, tuple):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    return str(value)


__all__ = ["record_cycle_outcome"]
