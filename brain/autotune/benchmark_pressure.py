"""Benchmark-candidate pressure signals for self-improvement planning."""

from __future__ import annotations

from collections import defaultdict
from typing import Any


def scan_benchmark_pressure(store: Any) -> list[dict[str, Any]]:
    """Return ImprovementTarget payloads from actionable benchmark candidates."""
    if store is None or not hasattr(store, "list_benchmark_candidates"):
        return []
    try:
        candidates = store.list_benchmark_candidates(
            statuses=["pending_triage", "needs_enrichment", "triaged", "proposed"],
            limit=300,
        )
    except Exception:
        return []

    by_lane: dict[str, dict[str, Any]] = defaultdict(_lane_bucket)
    for candidate in candidates:
        if getattr(candidate, "resolution_status", "open") in {
            "fixed",
            "invalid",
            "superseded",
        }:
            continue
        lane = str(getattr(candidate, "lane", "") or "").strip()
        if not lane:
            continue
        bucket = by_lane[lane]
        bucket["total"] += 1
        bucket["max_severity"] = max(
            int(bucket["max_severity"]),
            int(getattr(candidate, "severity", 1) or 1),
        )
        if getattr(candidate, "origin", None) == "real_failure":
            bucket["real_failure"] += 1
        bucket["candidate_ids"].append(str(candidate.candidate_id))
        status = str(getattr(candidate, "resolution_status", "open") or "open")
        bucket["resolution_statuses"][status] += 1
        bucket["statuses"][str(candidate.status)] += 1
        bucket["source_types"][str(candidate.source_type)] += 1
        bucket["failure_types"][str(candidate.failure_type)] += 1
        for pack in getattr(candidate, "pack_suggestions", []) or []:
            bucket["pack_suggestions"][str(pack)] += 1

    targets: list[dict[str, Any]] = []
    for lane, bucket in by_lane.items():
        total = int(bucket["total"])
        if total <= 0:
            continue
        real_failure = int(bucket["real_failure"])
        max_severity = int(bucket["max_severity"])
        priority = min(0.86, 0.25 + total * 0.04 + real_failure * 0.08 + max_severity * 0.05)
        targets.append(
            {
                "lane": lane,
                "signal_type": "benchmark_pressure",
                "domain": lane,
                "priority": priority,
                "rationale": (
                    f"Lane {lane!r}: {total} pending benchmark candidate(s), "
                    f"{real_failure} from real failures"
                ),
                "suggested_mutation": _mutation_for_lane(lane),
                "evidence": {
                    "candidate_count": total,
                    "real_failure_candidates": real_failure,
                    "max_severity": max_severity,
                    "candidate_ids": bucket["candidate_ids"][:10],
                    "resolution_statuses": dict(sorted(bucket["resolution_statuses"].items())),
                    "statuses": dict(sorted(bucket["statuses"].items())),
                    "source_types": dict(sorted(bucket["source_types"].items())),
                    "failure_types": dict(sorted(bucket["failure_types"].items())),
                    "pack_suggestions": dict(sorted(bucket["pack_suggestions"].items())),
                },
            }
        )
    return targets


def _lane_bucket() -> dict[str, Any]:
    return {
        "total": 0,
        "real_failure": 0,
        "max_severity": 1,
        "candidate_ids": [],
        "resolution_statuses": defaultdict(int),
        "statuses": defaultdict(int),
        "source_types": defaultdict(int),
        "failure_types": defaultdict(int),
        "pack_suggestions": defaultdict(int),
    }


def _mutation_for_lane(lane: str) -> str:
    if lane in {"vault_retrieval", "memory_retrieval"}:
        return "retrieval"
    if lane in {"autodata"}:
        return "config"
    return "prompt"


__all__ = ["scan_benchmark_pressure"]
