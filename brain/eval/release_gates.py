"""Release gate evaluation using decision traces."""

from __future__ import annotations

from dataclasses import dataclass
from math import ceil


@dataclass(frozen=True)
class ReleaseGateDecision:
    gate: str
    total_traces: int
    failure_rate: float
    blocked_rate: float
    recursive_budget_block_count: int
    recursive_budget_block_rate: float
    p95_latency_ms: int
    reasons: tuple[str, ...]


class ReleaseGateEvaluator:
    """Evaluate release readiness from runtime trace health."""

    def __init__(
        self,
        *,
        min_samples: int = 5,
        block_failure_rate: float = 0.20,
        degrade_failure_rate: float = 0.08,
        degrade_blocked_rate: float = 0.15,
        degrade_recursive_budget_block_rate: float = 0.10,
        degrade_p95_latency_ms: int = 5_000,
    ):
        self.min_samples = min_samples
        self.block_failure_rate = block_failure_rate
        self.degrade_failure_rate = degrade_failure_rate
        self.degrade_blocked_rate = degrade_blocked_rate
        self.degrade_recursive_budget_block_rate = degrade_recursive_budget_block_rate
        self.degrade_p95_latency_ms = degrade_p95_latency_ms

    def evaluate(self, rows: list[dict]) -> ReleaseGateDecision:
        total = len(rows)
        if total == 0:
            return ReleaseGateDecision(
                gate="HITL",
                total_traces=0,
                failure_rate=0.0,
                blocked_rate=0.0,
                recursive_budget_block_count=0,
                recursive_budget_block_rate=0.0,
                p95_latency_ms=0,
                reasons=("No traces available",),
            )

        failed = sum(1 for r in rows if str(r.get("status", "")).lower() == "failed")
        blocked = sum(1 for r in rows if str(r.get("status", "")).lower() == "blocked")
        recursive_budget_blocked = sum(1 for r in rows if bool(r.get("has_recursive_budget_block")))
        failure_rate = failed / total
        blocked_rate = blocked / total
        recursive_budget_block_rate = recursive_budget_blocked / total

        latencies = sorted(int(r.get("latency_ms", 0) or 0) for r in rows)
        p95_idx = max(0, min(total - 1, ceil(total * 0.95) - 1))
        p95_latency = latencies[p95_idx]

        reasons: list[str] = []
        if total < self.min_samples:
            reasons.append(f"Insufficient sample size ({total} < {self.min_samples})")
        if failure_rate >= self.block_failure_rate:
            reasons.append(
                f"Failure rate {failure_rate:.1%} exceeds block threshold {self.block_failure_rate:.1%}"  # noqa: E501
            )
        elif failure_rate >= self.degrade_failure_rate:
            reasons.append(
                f"Failure rate {failure_rate:.1%} exceeds degrade threshold {self.degrade_failure_rate:.1%}"  # noqa: E501
            )

        if blocked_rate >= self.degrade_blocked_rate:
            reasons.append(
                f"Blocked rate {blocked_rate:.1%} exceeds degrade threshold {self.degrade_blocked_rate:.1%}"  # noqa: E501
            )
        if recursive_budget_block_rate >= self.degrade_recursive_budget_block_rate:
            reasons.append(
                "Recursive budget block rate "
                f"{recursive_budget_block_rate:.1%} ({recursive_budget_blocked}/{total}) exceeds degrade threshold "  # noqa: E501
                f"{self.degrade_recursive_budget_block_rate:.1%}"
            )

        if p95_latency >= self.degrade_p95_latency_ms:
            reasons.append(
                f"p95 latency {p95_latency}ms exceeds threshold {self.degrade_p95_latency_ms}ms"
            )

        gate = "ALLOW"
        if total < self.min_samples:
            gate = "HITL"
        if failure_rate >= self.block_failure_rate:
            gate = "BLOCK"
        elif gate != "HITL" and (
            failure_rate >= self.degrade_failure_rate
            or blocked_rate >= self.degrade_blocked_rate
            or recursive_budget_block_rate >= self.degrade_recursive_budget_block_rate
            or p95_latency >= self.degrade_p95_latency_ms
        ):
            gate = "DEGRADE"

        if not reasons:
            reasons.append("All thresholds satisfied")

        return ReleaseGateDecision(
            gate=gate,
            total_traces=total,
            failure_rate=failure_rate,
            blocked_rate=blocked_rate,
            recursive_budget_block_count=recursive_budget_blocked,
            recursive_budget_block_rate=recursive_budget_block_rate,
            p95_latency_ms=p95_latency,
            reasons=tuple(reasons),
        )
