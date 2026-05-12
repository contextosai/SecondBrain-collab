"""DecisionRecord receipt builder — Phase 5 of the ContextOS harness.

Takes a finished SDK run (or any compatible result envelope) plus the
intent contract and produces a typed
:class:`brain.decisions.RuntimeDecisionRecord` containing evidence refs,
budget usage, manifest hash, and trace IDs.  The record replaces the
chat transcript as the audit primitive.
"""

from __future__ import annotations

from typing import Any

from brain.decisions import RuntimeDecisionRecord
from brain.decisions.record import DecisionActorType, DecisionStatus

from .intent_contract import IntentContract
from .manifest import ContextPackManifest


def build_decision_receipt(
    *,
    contract: IntentContract,
    run_result: Any,
    manifest: ContextPackManifest | None = None,
    evidence_refs: list[str] | None = None,
    output: dict[str, Any] | None = None,
    rationale: dict[str, Any] | None = None,
    approval_gate: str | None = None,
    actor_id: str = "",
    confidence: float = 1.0,
    status: DecisionStatus = DecisionStatus.DECIDED,
    extra_metadata: dict[str, Any] | None = None,
) -> RuntimeDecisionRecord:
    """Materialise a :class:`RuntimeDecisionRecord` from a run.

    ``run_result`` may be a :class:`brain.agent_sdk.SecondBrainRunResult`
    or any object exposing ``session_id``, ``cost_usd``, ``input_tokens``,
    ``output_tokens``, ``duration_s``, and ``stop_reason``.  Missing
    fields fall back to safe defaults.
    """

    def _get(name: str, default: Any = 0) -> Any:
        if run_result is None:
            return default
        if isinstance(run_result, dict):
            return run_result.get(name, default)
        return getattr(run_result, name, default)

    budget_usage = {
        "input_tokens": int(_get("input_tokens", 0) or 0),
        "output_tokens": int(_get("output_tokens", 0) or 0),
        "cost_usd": float(_get("cost_usd", 0.0) or 0.0),
        "duration_s": float(_get("duration_s", 0.0) or 0.0),
        "stop_reason": str(_get("stop_reason", "") or ""),
    }

    metadata: dict[str, Any] = {
        "intent_contract_version": contract.version,
        "session_id": str(_get("session_id", "") or ""),
        "side_effect_level": contract.side_effect_level.value,
        "approval_tier": contract.approval_tier,
    }
    if manifest is not None:
        metadata["pack_manifest"] = {
            "pack_name": manifest.pack_name,
            "version": manifest.version,
            "content_hash": manifest.content_hash(),
        }
    if extra_metadata:
        metadata.update(extra_metadata)

    return RuntimeDecisionRecord(
        decision_key=contract.intent,
        decision_version=contract.version,
        status=status,
        actor_type=DecisionActorType.AGENT,
        actor_id=actor_id or contract.intent.split(".")[0],
        intent_ref=contract.intent,
        context_snapshot_hash=manifest.content_hash() if manifest else "",
        output=output or {"text": str(_get("text", "") or "")[:4000]},
        confidence=max(0.0, min(1.0, confidence)),
        rationale=rationale or {},
        evidence_refs=list(evidence_refs or []),
        budget_usage=budget_usage,
        approval_gate=approval_gate,
        metadata=metadata,
    )


__all__ = ["build_decision_receipt"]
