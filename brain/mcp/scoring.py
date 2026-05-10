"""Deterministic quality and reputation scoring for MCP."""

from __future__ import annotations

from collections import defaultdict

from .models import (
    CapabilityQualityScore,
    CapabilityUsageStats,
    RegisteredMCPServer,
    ServerReputationScore,
)


class MCPScoringService:
    """Compute explainable MCP quality and reputation scores."""

    def capability_scores(self, stats: list[CapabilityUsageStats]) -> list[CapabilityQualityScore]:
        scores: list[CapabilityQualityScore] = []
        for item in stats:
            success_rate = (
                item.success_count / item.invocation_count if item.invocation_count else 0.0
            )
            failure_rate = (
                item.failure_count / item.invocation_count if item.invocation_count else 0.0
            )
            exposure_conversion = (
                item.invocation_count / item.exposure_count
                if item.exposure_count
                else (1.0 if item.invocation_count else 0.0)
            )
            approval_reject_rate = (
                item.approval_reject_count / item.approval_request_count
                if item.approval_request_count
                else 0.0
            )
            feedback_balance = item.positive_feedback_count - item.negative_feedback_count
            reliability = _clamp(
                25 + (success_rate * 75) - (failure_rate * 35) - (item.timeout_count * 8)
            )
            usefulness = _clamp(
                20
                + (success_rate * 50)
                + min(20, item.compile_count * 10)
                + (exposure_conversion * 20)
                - (item.policy_denial_count * 5)
                + (feedback_balance * 6)
                + min(15, item.task_success_count * 5)
            )
            safety = _clamp(90 - (item.approval_reject_count * 8) - (item.policy_denial_count * 6))
            friction = _clamp(
                90
                - (item.approval_request_count * 7)
                - (approval_reject_rate * 25)
                + min(10, item.approval_reuse_count * 2)
            )
            efficiency = _clamp(
                95 - min(75, item.median_latency_ms / 40) - min(20, item.retry_count * 3)
            )
            composite = (
                reliability * 0.30
                + usefulness * 0.25
                + safety * 0.20
                + friction * 0.15
                + efficiency * 0.10
            )
            explanation = [
                f"success_rate={success_rate:.2f}",
                f"exposure_conversion={exposure_conversion:.2f}",
            ]
            if item.approval_request_count:
                explanation.append(f"approval_requests={item.approval_request_count}")
            if item.approval_reject_count:
                explanation.append(f"approval_rejections={item.approval_reject_count}")
            if item.policy_denial_count:
                explanation.append(f"policy_denials={item.policy_denial_count}")
            if item.compile_count:
                explanation.append(f"compiled={item.compile_count}")
            if item.positive_feedback_count or item.negative_feedback_count:
                explanation.append(
                    f"feedback=+{item.positive_feedback_count}/-{item.negative_feedback_count}"
                )
            scores.append(
                CapabilityQualityScore(
                    qualified_name=item.qualified_name,
                    server_id=item.server_id,
                    capability_name=item.capability_name,
                    reliability_score=reliability,
                    usefulness_score=usefulness,
                    safety_score=safety,
                    friction_score=friction,
                    efficiency_score=efficiency,
                    composite_score=composite,
                    explanation=tuple(explanation),
                    stats=item,
                )
            )
        scores.sort(key=lambda item: (-item.composite_score, item.qualified_name))
        return scores

    def server_scores(
        self,
        stats: list[CapabilityUsageStats],
        *,
        servers: list[RegisteredMCPServer],
        quarantined_servers: set[str] | None = None,
    ) -> list[ServerReputationScore]:
        grouped: dict[str, list[CapabilityUsageStats]] = defaultdict(list)
        for item in stats:
            grouped[item.server_id].append(item)
        quarantined = quarantined_servers or set()
        payload: list[ServerReputationScore] = []
        for server in servers:
            items = grouped.get(server.server_id, [])
            invocation_count = sum(item.invocation_count for item in items)
            success_count = sum(item.success_count for item in items)
            failure_count = sum(item.failure_count for item in items)
            approval_rejects = sum(item.approval_reject_count for item in items)
            policy_denials = sum(item.policy_denial_count for item in items)
            median_latency = max((item.median_latency_ms for item in items), default=0)
            success_rate = success_count / invocation_count if invocation_count else 0.0
            failure_rate = failure_count / invocation_count if invocation_count else 0.0
            reliability = _clamp(35 + (success_rate * 60) - (failure_rate * 40))
            safety = _clamp(90 - (approval_rejects * 6) - (policy_denials * 4))
            operator_burden = _clamp(95 - min(45, median_latency / 50) - (failure_count * 3))
            reputation = reliability * 0.45 + safety * 0.35 + operator_burden * 0.20
            state = "healthy"
            explanation = [f"invocations={invocation_count}", f"success_rate={success_rate:.2f}"]
            if server.server_id in quarantined:
                state = "quarantined"
                reputation = min(reputation, 20.0)
                explanation.append("manual_quarantine")
            elif server.policy_profile == "experimental_blocked":
                state = "blocked"
                reputation = min(reputation, 10.0)
                explanation.append("policy_profile_blocked")
            elif failure_rate >= 0.5 or failure_count >= 3:
                state = "degraded"
                explanation.append("failure_pressure")
            elif failure_count > 0 or median_latency > 2_000:
                state = "probationary"
                explanation.append("stability_watch")
            payload.append(
                ServerReputationScore(
                    server_id=server.server_id,
                    reputation_score=reputation,
                    state=state,
                    reliability_score=reliability,
                    safety_score=safety,
                    operator_burden_score=operator_burden,
                    explanation=tuple(explanation),
                    capability_count=len(items),
                )
            )
        payload.sort(key=lambda item: (-item.reputation_score, item.server_id))
        return payload


def _clamp(value: float) -> float:
    return max(0.0, min(100.0, value))
