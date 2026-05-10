"""Build operator-facing review summaries and static artifacts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from brain.autotune.meta import build_meta_report
from brain.autotune.review_render import render_review_site
from brain.autotune.store import AutotuneStore


def build_review_artifacts(*, store: AutotuneStore, output_root: Path) -> dict[str, str]:
    output_root.mkdir(parents=True, exist_ok=True)
    summaries = {
        "promotions_summary": build_promotions_summary(store=store),
        "benchmark_triage_summary": build_benchmark_triage_summary(store=store),
        "lane_health_summary": build_lane_health_summary(store=store),
        "prompt_lane_research_summary": build_prompt_lane_research_summary(store=store),
        "conversation_improvement_summary": build_conversation_improvement_summary(store=store),
        "blocked_promotions_summary": build_blocked_promotions_summary(store=store),
    }
    summaries["review_summary"] = build_review_summary(
        store=store,
        promotions_summary=summaries["promotions_summary"],
        benchmark_triage_summary=summaries["benchmark_triage_summary"],
        lane_health_summary=summaries["lane_health_summary"],
        prompt_lane_research_summary=summaries["prompt_lane_research_summary"],
        conversation_improvement_summary=summaries["conversation_improvement_summary"],
    )
    written: dict[str, str] = {}
    for name, payload in summaries.items():
        path = output_root / f"{name}.json"
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=True), encoding="utf-8")
        written[name] = str(path)
    pages = render_review_site(output_root=output_root, summaries=summaries)
    written.update({f"page:{name}": str(path) for name, path in pages.items()})
    return written


def build_promotions_summary(*, store: AutotuneStore) -> dict[str, Any]:
    rows = store.list_promotion_bundles(limit=100)
    ranked = sorted(rows, key=_promotion_priority, reverse=True)
    blocked = build_blocked_promotions_summary(store=store)
    return {
        "count": len(rows),
        "pending_review_count": sum(1 for row in rows if row.review_state == "pending_review"),
        "approved_count": sum(1 for row in rows if row.review_state == "approved"),
        "rejected_count": sum(1 for row in rows if row.review_state == "rejected"),
        "deferred_count": sum(1 for row in rows if row.review_state == "deferred"),
        "blocked_count": blocked["blocked_count"],
        "blocked_items": blocked["items"],
        "items": [
            {
                **row.model_dump(mode="json"),
                "computed_review_priority": _promotion_priority(row),
            }
            for row in ranked
        ],
    }


def build_benchmark_triage_summary(*, store: AutotuneStore) -> dict[str, Any]:
    rows = store.list_benchmark_candidates(limit=300)
    ranked = sorted(rows, key=_benchmark_priority, reverse=True)
    by_lane: dict[str, int] = {}
    failure_types: dict[str, int] = {}
    for row in rows:
        by_lane[row.lane] = by_lane.get(row.lane, 0) + 1
        failure_types[row.failure_type] = failure_types.get(row.failure_type, 0) + 1
    return {
        "count": len(rows),
        "pending_triage_count": sum(
            1 for row in rows if row.status in {"pending_triage", "proposed"}
        ),
        "needs_enrichment_count": sum(1 for row in rows if row.status == "needs_enrichment"),
        "duplicate_count": sum(1 for row in rows if row.status == "duplicate"),
        "by_lane": dict(sorted(by_lane.items())),
        "failure_type_counts": dict(sorted(failure_types.items())),
        "items": [
            {
                **row.model_dump(mode="json"),
                "triage_priority": _benchmark_priority(row),
            }
            for row in ranked
        ],
    }


def build_lane_health_summary(*, store: AutotuneStore) -> dict[str, Any]:
    health_rows = store.list_lane_health()
    reports = {row.lane: store.build_report(lane=row.lane, last=10) for row in health_rows}
    items: list[dict[str, Any]] = []
    for health in health_rows:
        report = reports[health.lane]
        prompt_stalled = bool(
            health.lane == "repl_prompt"
            and report.best_primary_value is not None
            and report.best_primary_value >= 0.99
            and report.active_benchmark_counts.get("hard", 0) > 0
        )
        priority = _lane_intervention_priority(
            health=health, report=report, prompt_stalled=prompt_stalled
        )
        items.append(
            {
                "lane": health.lane,
                "health": health.model_dump(mode="json"),
                "report": report.model_dump(mode="json"),
                "intervention_priority": priority,
                "state": _lane_state_label(
                    health_status=health.status, prompt_stalled=prompt_stalled
                ),
                "prompt_smoke_saturated": prompt_stalled,
            }
        )
    items.sort(key=lambda item: float(item["intervention_priority"]), reverse=True)
    return {
        "generated_from": len(items),
        "items": items,
    }


def build_prompt_lane_research_summary(*, store: AutotuneStore) -> dict[str, Any]:
    runs = store.list_runs(lane="repl_prompt", limit=200)
    candidates = store.list_benchmark_candidates(lane="repl_prompt", limit=200)
    cases = store.list_benchmark_cases(lane="repl_prompt", active_only=True)
    by_pack: dict[str, dict[str, float]] = {}
    failure_targets: dict[str, int] = {}
    for run in runs:
        pack = run.pack or "core"
        bucket = by_pack.setdefault(pack, {"runs": 0.0, "kept": 0.0, "avg_gain_sum": 0.0})
        bucket["runs"] += 1
        if run.status == "kept":
            bucket["kept"] += 1
        bucket["avg_gain_sum"] += float(run.effective_primary_gain or 0.0)
        proposal = run.metadata.get("proposal", {}) if isinstance(run.metadata, dict) else {}
        for failure_type in (
            proposal.get("target_failure_types", []) if isinstance(proposal, dict) else []
        ):
            failure_targets[str(failure_type)] = failure_targets.get(str(failure_type), 0) + 1
    by_pack_summary = {
        pack: {
            "runs": int(values["runs"]),
            "kept": int(values["kept"]),
            "avg_gain": round(values["avg_gain_sum"] / max(values["runs"], 1.0), 6),
        }
        for pack, values in sorted(by_pack.items())
    }
    return {
        "lane": "repl_prompt",
        "run_count": len(runs),
        "candidate_count": len(candidates),
        "case_count": len(cases),
        "pack_counts": store.benchmark_case_counts("repl_prompt"),
        "case_origin_counts": store.benchmark_case_origin_counts("repl_prompt"),
        "failure_type_counts": store.benchmark_candidate_failure_counts("repl_prompt"),
        "targeted_failure_types": dict(sorted(failure_targets.items())),
        "by_pack": by_pack_summary,
        "smoke_saturated": by_pack_summary.get("smoke", {}).get("avg_gain", 0.0) == 0.0
        and store.build_report(lane="repl_prompt", last=5).best_primary_value == 1.0,
    }


def build_conversation_improvement_summary(*, store: AutotuneStore) -> dict[str, Any]:
    batches = store.list_improvement_batches(limit=10)
    newest_batches: list[dict[str, Any]] = []
    route_distribution: dict[str, int] = {}
    decision_counts: dict[str, int] = {}
    unresolved: list[dict[str, Any]] = []
    auto_runnable = 0
    manual_only = 0
    latest_run_outcomes: dict[str, str] = {}
    synthetic_guard_status: dict[str, Any] = {}
    for batch in batches:
        cases = store.list_improvement_cases(batch_id=batch.batch_id)
        decisions = store.latest_improvement_decisions(batch_id=batch.batch_id)
        latest_run = store.latest_improvement_run_report(batch_id=batch.batch_id)
        newest_batches.append(
            {
                "batch_id": batch.batch_id,
                "created_at": batch.created_at.isoformat(),
                "status": batch.status,
                "case_count": len(cases),
                "approved_count": sum(
                    1 for decision in decisions.values() if decision.decision == "approved"
                ),
            }
        )
        for case in cases:
            route_distribution[case.route] = route_distribution.get(case.route, 0) + 1
            if case.auto_runnable:
                auto_runnable += 1
            elif not case.guard_only:
                manual_only += 1
            decision = decisions.get(case.improvement_case_id)
            if decision is not None:
                decision_counts[decision.decision] = decision_counts.get(decision.decision, 0) + 1
            if not case.guard_only and decision is None:
                unresolved.append(
                    {
                        "improvement_case_id": case.improvement_case_id,
                        "batch_id": batch.batch_id,
                        "route": case.route,
                        "priority_score": case.priority_score,
                        "query": case.query,
                    }
                )
        if latest_run is not None:
            for route_run in latest_run.route_runs:
                latest_run_outcomes[route_run.route] = route_run.status
                synthetic_guard_status[route_run.route] = route_run.synthetic_guard_summary
    unresolved.sort(key=lambda item: float(item["priority_score"]), reverse=True)
    return {
        "newest_batches": newest_batches,
        "top_unresolved_cases": unresolved[:10],
        "route_distribution": dict(sorted(route_distribution.items())),
        "decision_counts": dict(sorted(decision_counts.items())),
        "auto_runnable_count": auto_runnable,
        "manual_only_count": manual_only,
        "latest_run_outcomes_by_route": latest_run_outcomes,
        "synthetic_guard_status": synthetic_guard_status,
    }


def build_blocked_promotions_summary(*, store: AutotuneStore, limit: int = 50) -> dict[str, Any]:
    """Surface kept runs whose promotion was blocked by the promotion gate.

    Queries recent kept runs, inspects their metadata for a ``promotion_gate``
    key written by :func:`brain.autotune.promotion_gate.evaluate_promotion_gate`,
    and returns only those where ``allowed`` is False.
    """
    runs = store.list_runs(limit=limit)
    blocked: list[dict[str, Any]] = []
    for run in runs:
        if run.status != "kept":
            continue
        gate = run.metadata.get("promotion_gate") if isinstance(run.metadata, dict) else None
        if not isinstance(gate, dict):
            continue
        if gate.get("allowed") is not False:
            continue
        blocked.append(
            {
                "run_id": run.run_id,
                "lane": run.lane,
                "started_at": run.started_at.isoformat(),
                "primary_metric_value": run.primary_metric_value,
                "baseline_primary_value": run.baseline_primary_value,
                "gate_reasons": gate.get("reasons", []),
                "gate_warnings": gate.get("warnings", []),
                "gate_checks": gate.get("checks", {}),
            }
        )
    return {
        "blocked_count": len(blocked),
        "items": blocked,
    }


def build_review_summary(
    *,
    store: AutotuneStore,
    promotions_summary: dict[str, Any],
    benchmark_triage_summary: dict[str, Any],
    lane_health_summary: dict[str, Any],
    prompt_lane_research_summary: dict[str, Any],
    conversation_improvement_summary: dict[str, Any],
) -> dict[str, Any]:
    meta = build_meta_report(store=store)
    top_promotions = promotions_summary["items"][:5]
    top_benchmarks = benchmark_triage_summary["items"][:5]
    top_lanes = lane_health_summary["items"][:5]
    blocked_promotions = build_blocked_promotions_summary(store=store)
    return {
        "top_promotions": top_promotions,
        "top_benchmarks": top_benchmarks,
        "top_lanes": top_lanes,
        "prompt_lane": prompt_lane_research_summary,
        "conversation_improvement": conversation_improvement_summary,
        "blocked_promotions": blocked_promotions,
        "meta": meta,
        "sessions": [session.model_dump(mode="json") for session in store.list_sessions(limit=10)],
    }


def _promotion_priority(bundle: Any) -> float:
    state_bonus = {
        "pending_review": 5.0,
        "deferred": 3.5,
        "approved": 0.0,
        "rejected": 0.0,
    }.get(bundle.review_state, 1.0)
    before = _first_metric(bundle.metrics_before)
    after = _first_metric(bundle.metrics_after)
    gain = max(0.0, after - before)
    confirmation_bonus = 1.0 if bundle.confirmation_status == "passed" else 0.25
    impact_bonus = min(2.0, 0.5 * len(bundle.impacted_lanes))
    risk_penalty = min(2.0, 0.5 * len(bundle.risk_notes))
    return round(state_bonus + (gain * 100.0) + confirmation_bonus + impact_bonus - risk_penalty, 4)


def _benchmark_priority(candidate: Any) -> float:
    status_bonus = {
        "pending_triage": 4.0,
        "proposed": 3.5,
        "needs_enrichment": 3.0,
        "triaged": 2.0,
        "promoted": 0.0,
        "rejected": 0.0,
        "duplicate": 0.0,
    }.get(candidate.status, 1.0)
    origin_bonus = 1.5 if candidate.origin == "real_failure" else 0.0
    duplicate_penalty = -2.0 if candidate.duplicate_of else 0.0
    return round(
        status_bonus
        + float(candidate.severity)
        + float(candidate.difficulty_score)
        + origin_bonus
        + duplicate_penalty,
        4,
    )


def _lane_intervention_priority(*, health: Any, report: Any, prompt_stalled: bool) -> float:
    status_bonus = {
        "paused": 5.0,
        "degraded": 4.0,
        "invalidated": 3.0,
        "healthy": 1.0,
    }.get(health.status, 1.0)
    confirmation_penalty = float(report.confirmation_failed_count)
    failure_pressure = float(health.recent_failure_rate * 5.0)
    triage_pressure = (
        float(
            report.candidate_status_counts.get("pending_triage", 0)
            + report.candidate_status_counts.get("needs_enrichment", 0)
        )
        * 0.25
    )
    stall_bonus = 2.0 if prompt_stalled else 0.0
    return round(
        status_bonus + confirmation_penalty + failure_pressure + triage_pressure + stall_bonus, 4
    )


def _lane_state_label(*, health_status: str, prompt_stalled: bool) -> str:
    if prompt_stalled:
        return "stalled"
    if health_status == "degraded":
        return "unstable"
    if health_status == "paused":
        return "paused"
    if health_status == "invalidated":
        return "invalidated"
    return "improving"


def _first_metric(metrics: dict[str, Any]) -> float:
    if not metrics:
        return 0.0
    value = next(iter(metrics.values()))
    return float(value) if isinstance(value, (int, float)) else 0.0
