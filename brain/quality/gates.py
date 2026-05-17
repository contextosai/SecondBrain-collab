"""Composite release gating for the quality control plane."""

from __future__ import annotations

from dataclasses import dataclass

from brain.eval.release_gates import ReleaseGateEvaluator

from .models import QualityGateDecision, QualityGateInput, utc_now

_BLOCKING_REGRESSION_PREFIXES = (
    "process_contract_failed:",
    "self_improvement_error:",
    "self_improvement_experiment_failed:",
    "self_improvement_experiment_missing:",
    "self_improvement_reward_malformed:",
    "self_improvement_safety_penalty:",
)

_HITL_REGRESSION_PREFIXES = (
    "self_improvement_experiment_underpowered:",
    "self_improvement_experiment_inconclusive:",
    "self_improvement_experiment_not_run:",
)


def _suite_relevant(surface: str, targets: list[str]) -> bool:
    if surface in {"", "all"}:
        return True
    return surface in targets


@dataclass(slots=True)
class CompositeQualityGateEvaluator:
    """Wrap the legacy runtime release gate with deterministic and judged signals."""

    legacy: ReleaseGateEvaluator = ReleaseGateEvaluator()
    min_trace_coverage_pct: float = 80.0
    block_trace_coverage_pct: float = 50.0
    degrade_judge_threshold: float = 0.70
    block_judge_threshold: float = 0.45

    def evaluate(self, gate_input: QualityGateInput) -> QualityGateDecision:
        legacy = self.legacy.evaluate(gate_input.trace_rows)
        reasons: list[str] = list(legacy.reasons)
        gate = legacy.gate

        event_cov = float(
            ((gate_input.trace_coverage.get("events") or {}).get("coverage_pct", 0.0) or 0.0)
        )
        tool_cov = float(
            ((gate_input.trace_coverage.get("tool_calls") or {}).get("coverage_pct", 0.0) or 0.0)
        )
        min_cov = min(event_cov or 0.0, tool_cov or 0.0)

        relevant_suite_failures = [
            suite
            for suite in gate_input.suites
            if suite.status in {"failed", "error"}
            and _suite_relevant(gate_input.relevant_surface, suite.coverage_targets)
        ]
        if relevant_suite_failures:
            gate = "BLOCK"
            reasons.append(
                "Deterministic or scenario suites failed: "
                + ", ".join(sorted(suite.suite_name for suite in relevant_suite_failures))
            )
        pending_replay_suites = [
            suite
            for suite in gate_input.suites
            if suite.suite_name.startswith("internal_replay:")
            and suite.status in {"pending", "proposed", "running"}
            and _suite_relevant(gate_input.relevant_surface, suite.coverage_targets)
        ]
        if pending_replay_suites and gate != "BLOCK":
            gate = "HITL"
            reasons.append(
                "Internal replay suites are pending: "
                + ", ".join(sorted(suite.suite_name for suite in pending_replay_suites))
            )

        if min_cov and min_cov < self.block_trace_coverage_pct:
            gate = "BLOCK"
            reasons.append(
                f"Trace coverage is broken ({min_cov:.1f}% < {self.block_trace_coverage_pct:.1f}%)"
            )
        elif gate != "BLOCK" and min_cov and min_cov < self.min_trace_coverage_pct:
            if gate != "HITL":
                gate = "DEGRADE"
            reasons.append(
                f"Trace coverage is degraded ({min_cov:.1f}% < {self.min_trace_coverage_pct:.1f}%)"
            )

        judge_scores = list(gate_input.judge_scores.values())
        if judge_scores:
            min_judge = min(judge_scores)
            if min_judge < self.block_judge_threshold:
                gate = "BLOCK"
                reasons.append(
                    f"Judge score dropped below block threshold ({min_judge:.2f} < {self.block_judge_threshold:.2f})"  # noqa: E501
                )
            elif gate not in {"BLOCK", "HITL"} and min_judge < self.degrade_judge_threshold:
                gate = "DEGRADE"
                reasons.append(
                    f"Judge score dropped below degrade threshold ({min_judge:.2f} < {self.degrade_judge_threshold:.2f})"  # noqa: E501
                )

        active_regression_flags = sorted(dict.fromkeys(gate_input.regression_flags))
        blocking_regression_flags = _prefixed_flags(
            active_regression_flags, _BLOCKING_REGRESSION_PREFIXES
        )
        hitl_regression_flags = _prefixed_flags(active_regression_flags, _HITL_REGRESSION_PREFIXES)
        if blocking_regression_flags:
            gate = "BLOCK"
            reasons.append(
                "Blocking regression flags detected: " + ", ".join(blocking_regression_flags)
            )
        elif hitl_regression_flags and gate != "BLOCK":
            gate = "HITL"
            reasons.append(
                "Human review required for incomplete self-improvement evidence: "
                + ", ".join(hitl_regression_flags)
            )
        elif gate != "BLOCK" and active_regression_flags and gate not in {"HITL"}:
            gate = "DEGRADE"
            reasons.append(
                "Active regression flags detected: " + ", ".join(active_regression_flags)
            )

        if not reasons:
            reasons = ["All thresholds satisfied"]
            gate = "ALLOW"

        return QualityGateDecision(
            gate_id=f"gate:{gate_input.relevant_surface}:latest",
            gate=gate,  # type: ignore[arg-type]
            relevant_surface=gate_input.relevant_surface,
            total_traces=legacy.total_traces,
            failure_rate=legacy.failure_rate,
            blocked_rate=legacy.blocked_rate,
            recursive_budget_block_count=legacy.recursive_budget_block_count,
            recursive_budget_block_rate=legacy.recursive_budget_block_rate,
            p95_latency_ms=legacy.p95_latency_ms,
            reasons=reasons,
            metrics={
                "event_trace_coverage_pct": event_cov,
                "tool_trace_coverage_pct": tool_cov,
                "judge_scores": gate_input.judge_scores,
                "active_regression_flags": active_regression_flags,
                "blocking_regression_flags": blocking_regression_flags,
                "hitl_regression_flags": hitl_regression_flags,
                "relevant_suite_failures": [suite.suite_name for suite in relevant_suite_failures],
                "pending_replay_suites": [suite.suite_name for suite in pending_replay_suites],
            },
            updated_at=utc_now(),
        )


def _prefixed_flags(flags: list[str], prefixes: tuple[str, ...]) -> list[str]:
    return [flag for flag in flags if flag.startswith(prefixes)]
