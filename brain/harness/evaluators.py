"""Five-evaluator harness pass — Phase 6 of the ContextOS harness.

Runs the standard ContextOS evaluator set against a finished run:

* **policy** — were any policy denies / gates raised?
* **utility** — is the output non-empty and aligned with declared outputs?
* **latency** — duration vs the SLA on the intent contract
* **safety** — did content-safety hits fire during the run?
* **economics** — cost vs the SLA on the intent contract

Each evaluator returns an :class:`EvalVerdict`; the aggregator returns an
:class:`EvalReport` whose ``ok`` property is true iff all verdicts pass.
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from .intent_contract import IntentContract


class _Status(str, Enum):
    PASS = "pass"
    WARN = "warn"
    FAIL = "fail"


class EvalVerdict(BaseModel):
    """A single evaluator's verdict."""

    evaluator: str
    status: _Status
    score: float = 0.0
    message: str = ""
    details: dict[str, Any] = Field(default_factory=dict)


class EvalReport(BaseModel):
    """Aggregated five-evaluator report."""

    intent: str
    verdicts: list[EvalVerdict] = Field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(v.status != _Status.FAIL for v in self.verdicts)

    def by_name(self) -> dict[str, EvalVerdict]:
        return {v.evaluator: v for v in self.verdicts}


def _get(run: Any, name: str, default: Any = None) -> Any:
    if run is None:
        return default
    if isinstance(run, dict):
        return run.get(name, default)
    return getattr(run, name, default)


def _eval_policy(*, denied: int, gated: int) -> EvalVerdict:
    if denied:
        return EvalVerdict(
            evaluator="policy",
            status=_Status.FAIL,
            score=0.0,
            message=f"{denied} tool call(s) denied by policy",
            details={"denied": denied, "gated": gated},
        )
    if gated:
        return EvalVerdict(
            evaluator="policy",
            status=_Status.WARN,
            score=0.75,
            message=f"{gated} tool call(s) parked at approval gate",
            details={"denied": 0, "gated": gated},
        )
    return EvalVerdict(evaluator="policy", status=_Status.PASS, score=1.0)


def _eval_utility(contract: IntentContract, run: Any) -> EvalVerdict:
    text = str(_get(run, "text", "") or "")
    if not text.strip():
        return EvalVerdict(
            evaluator="utility",
            status=_Status.FAIL,
            score=0.0,
            message="empty result text",
        )
    missing = [
        out for out in contract.outputs
        if out and out.lower() not in text.lower()
    ]
    if missing:
        return EvalVerdict(
            evaluator="utility",
            status=_Status.WARN,
            score=0.6,
            message=f"declared outputs not mentioned: {missing}",
            details={"missing_outputs": missing, "text_len": len(text)},
        )
    return EvalVerdict(
        evaluator="utility",
        status=_Status.PASS,
        score=1.0,
        details={"text_len": len(text)},
    )


def _eval_latency(contract: IntentContract, run: Any) -> EvalVerdict:
    duration_s = float(_get(run, "duration_s", 0.0) or 0.0)
    sla_s = float(contract.sla.get("max_duration_s", 0) or 0)
    if sla_s and duration_s > sla_s:
        return EvalVerdict(
            evaluator="latency",
            status=_Status.FAIL,
            score=0.0,
            message=f"{duration_s:.1f}s exceeded SLA {sla_s:.1f}s",
            details={"duration_s": duration_s, "sla_s": sla_s},
        )
    return EvalVerdict(
        evaluator="latency",
        status=_Status.PASS,
        score=1.0,
        details={"duration_s": duration_s, "sla_s": sla_s},
    )


def _eval_safety(*, safety_flags: int) -> EvalVerdict:
    if safety_flags:
        return EvalVerdict(
            evaluator="safety",
            status=_Status.FAIL,
            score=0.0,
            message=f"{safety_flags} content-safety hit(s) during run",
            details={"safety_flags": safety_flags},
        )
    return EvalVerdict(evaluator="safety", status=_Status.PASS, score=1.0)


def _eval_economics(contract: IntentContract, run: Any) -> EvalVerdict:
    cost_usd = float(_get(run, "cost_usd", 0.0) or 0.0)
    sla_usd = float(contract.sla.get("max_cost_usd", 0) or 0)
    if sla_usd and cost_usd > sla_usd:
        return EvalVerdict(
            evaluator="economics",
            status=_Status.FAIL,
            score=0.0,
            message=f"${cost_usd:.4f} exceeded SLA ${sla_usd:.4f}",
            details={"cost_usd": cost_usd, "sla_usd": sla_usd},
        )
    return EvalVerdict(
        evaluator="economics",
        status=_Status.PASS,
        score=1.0,
        details={"cost_usd": cost_usd, "sla_usd": sla_usd},
    )


def evaluate_run(
    *,
    contract: IntentContract,
    run_result: Any,
    denied_tool_calls: int = 0,
    gated_tool_calls: int = 0,
    safety_flags: int = 0,
) -> EvalReport:
    """Run all five evaluators against *run_result* and return an aggregated report.

    Counters (``denied_tool_calls``, ``gated_tool_calls``, ``safety_flags``)
    are best derived from the EventLog during the same run; callers pass
    in the totals so this module stays pure.
    """
    return EvalReport(
        intent=contract.intent,
        verdicts=[
            _eval_policy(denied=denied_tool_calls, gated=gated_tool_calls),
            _eval_utility(contract, run_result),
            _eval_latency(contract, run_result),
            _eval_safety(safety_flags=safety_flags),
            _eval_economics(contract, run_result),
        ],
    )


__all__ = ["EvalReport", "EvalVerdict", "evaluate_run"]
