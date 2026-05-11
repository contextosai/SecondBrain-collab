"""Shared token, cost, and context quota accounting primitives."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Iterable, Literal

from pydantic import BaseModel, Field

QuotaEnforcementMode = Literal["observe", "approval", "pause", "hard_stop"]
QuotaDecisionStatus = Literal["allowed", "warned", "approval_required", "paused", "blocked"]


def _coerce_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str) and value.strip():
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _event_type(event: Any) -> str:
    if isinstance(event, dict):
        return str(event.get("type") or "")
    return str(getattr(event, "type", "") or "")


def _event_payload(event: Any) -> dict[str, Any]:
    payload = event.get("payload") if isinstance(event, dict) else getattr(event, "payload", {})
    return dict(payload) if isinstance(payload, dict) else {"value": payload}


def _fingerprint(breaches: list[dict[str, Any]]) -> str:
    if not breaches:
        return ""
    source = [
        {
            "code": row.get("code"),
            "severity": row.get("severity"),
            "threshold": row.get("threshold"),
        }
        for row in breaches
    ]
    encoded = json.dumps(source, sort_keys=True, ensure_ascii=True, default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:24]


def _breach(
    *,
    code: str,
    label: str,
    severity: str,
    detail: str,
    value: Any = None,
    threshold: Any = None,
) -> dict[str, Any]:
    payload = {
        "code": code,
        "label": label,
        "severity": severity,
        "detail": detail,
    }
    if value is not None:
        payload["value"] = value
    if threshold is not None:
        payload["threshold"] = threshold
    return payload


class UsageBreakdown(BaseModel):
    """Normalized usage for one provider call, turn, or session rollup."""

    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    cache_read_tokens: int = Field(default=0, ge=0)
    cache_creation_tokens: int = Field(default=0, ge=0)
    cost_usd: float | None = Field(default=None, ge=0.0)
    estimated_cost_usd: float | None = Field(default=None, ge=0.0)
    usage_available: bool = True
    provider: str = ""
    model: str = ""
    session_id: str = ""
    turn_id: str = ""
    source: str = ""

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def effective_cost_usd(self) -> float | None:
        if self.cost_usd is not None:
            return float(self.cost_usd)
        if self.estimated_cost_usd is not None:
            return float(self.estimated_cost_usd)
        return None

    @classmethod
    def from_provider_result(
        cls,
        result: Any,
        *,
        provider: str = "",
        model: str = "",
        session_id: str = "",
        turn_id: str = "",
        source: str = "provider_result",
    ) -> "UsageBreakdown":
        cost = _coerce_number(getattr(result, "cost_usd", None))
        return cls(
            input_tokens=int(getattr(result, "input_tokens", 0) or 0),
            output_tokens=int(getattr(result, "output_tokens", 0) or 0),
            cache_read_tokens=int(getattr(result, "cache_read_tokens", 0) or 0),
            cache_creation_tokens=int(getattr(result, "cache_creation_tokens", 0) or 0),
            cost_usd=round(cost, 8) if cost is not None else None,
            estimated_cost_usd=round(cost, 8) if cost is not None else None,
            usage_available=bool(getattr(result, "usage_available", True)),
            provider=provider,
            model=model,
            session_id=session_id,
            turn_id=turn_id,
            source=source,
        )

    @classmethod
    def from_payload(cls, payload: dict[str, Any], *, source: str = "") -> "UsageBreakdown":
        cost = _coerce_number(payload.get("cost_usd"))
        estimated = _coerce_number(payload.get("estimated_cost_usd"))
        cache_read = payload.get("cache_read_tokens", payload.get("cache_read_input_tokens", 0))
        cache_creation = payload.get(
            "cache_creation_tokens",
            payload.get("cache_creation_input_tokens", 0),
        )
        return cls(
            input_tokens=int(_coerce_number(payload.get("input_tokens")) or 0),
            output_tokens=int(_coerce_number(payload.get("output_tokens")) or 0),
            cache_read_tokens=int(_coerce_number(cache_read) or 0),
            cache_creation_tokens=int(_coerce_number(cache_creation) or 0),
            cost_usd=round(cost, 8) if cost is not None else None,
            estimated_cost_usd=round(estimated, 8) if estimated is not None else None,
            usage_available=bool(payload.get("usage_available", True)),
            provider=str(payload.get("provider") or ""),
            model=str(payload.get("model") or ""),
            session_id=str(payload.get("session_id") or ""),
            turn_id=str(payload.get("turn_id") or ""),
            source=source or str(payload.get("source") or ""),
        )

    def combine(self, other: "UsageBreakdown") -> "UsageBreakdown":
        left_cost = self.effective_cost_usd
        right_cost = other.effective_cost_usd
        total_cost = None
        if left_cost is not None or right_cost is not None:
            total_cost = round(float(left_cost or 0.0) + float(right_cost or 0.0), 8)
        return UsageBreakdown(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_read_tokens=self.cache_read_tokens + other.cache_read_tokens,
            cache_creation_tokens=self.cache_creation_tokens + other.cache_creation_tokens,
            cost_usd=total_cost,
            estimated_cost_usd=total_cost,
            usage_available=self.usage_available and other.usage_available,
            provider=other.provider or self.provider,
            model=other.model or self.model,
            session_id=other.session_id or self.session_id,
            turn_id=other.turn_id or self.turn_id,
            source=other.source or self.source,
        )

    def to_payload(self, *, include_aliases: bool = True) -> dict[str, Any]:
        payload = self.model_dump(mode="json", exclude_none=True)
        payload["total_tokens"] = self.total_tokens
        if self.effective_cost_usd is not None and "estimated_cost_usd" not in payload:
            payload["estimated_cost_usd"] = round(float(self.effective_cost_usd), 8)
        if include_aliases:
            payload["cache_read_input_tokens"] = self.cache_read_tokens
            payload["cache_creation_input_tokens"] = self.cache_creation_tokens
        return payload


class QuotaPolicy(BaseModel):
    """Shared quota thresholds for chat, background, and agentic runtime surfaces."""

    enabled: bool = True
    enforcement_mode: QuotaEnforcementMode = "approval"
    max_session_tokens: int | None = Field(default=100_000, ge=1)
    max_turn_tokens: int | None = Field(default=None, ge=1)
    max_cost_usd: float | None = Field(default=5.0, ge=0.0)
    max_context_usage_pct: float | None = Field(default=95.0, ge=0.0, le=100.0)
    warn_at_pct: float = Field(default=80.0, ge=1.0, le=100.0)
    context_warning_pct: float = Field(default=75.0, ge=0.0, le=100.0)
    context_compaction_pct: float = Field(default=85.0, ge=0.0, le=100.0)
    context_approval_pct: float = Field(default=95.0, ge=0.0, le=100.0)
    max_requests_per_minute: int | None = Field(default=None, ge=1)
    max_tokens_per_minute: int | None = Field(default=None, ge=1)

    @classmethod
    def from_health_policy(cls, policy: Any) -> "QuotaPolicy":
        action = str(getattr(policy, "action", "approval") or "approval")
        mode: QuotaEnforcementMode = "pause" if action == "pause" else "approval"
        return cls(
            enabled=bool(getattr(policy, "enabled", True)),
            enforcement_mode=mode,
            max_session_tokens=getattr(policy, "max_total_tokens", None),
            max_cost_usd=getattr(policy, "max_cost_usd", None),
            max_context_usage_pct=getattr(policy, "max_context_usage_pct", None),
        )


class QuotaLedger(BaseModel):
    """Durable rollup of usage and context pressure for one scope."""

    session_id: str = ""
    turn_id: str = ""
    usage: UsageBreakdown = Field(default_factory=UsageBreakdown)
    turns: int = 0
    context_tokens: int | None = None
    context_usage_pct: float | None = None

    @classmethod
    def from_usage(
        cls,
        usage: UsageBreakdown,
        *,
        session_id: str = "",
        turn_id: str = "",
        turns: int = 0,
        context_tokens: int | None = None,
        context_usage_pct: float | None = None,
    ) -> "QuotaLedger":
        return cls(
            session_id=session_id or usage.session_id,
            turn_id=turn_id or usage.turn_id,
            usage=usage,
            turns=turns,
            context_tokens=context_tokens,
            context_usage_pct=context_usage_pct,
        )

    @classmethod
    def from_events(cls, events: Iterable[Any], *, session_id: str = "") -> "QuotaLedger":
        event_list = list(events)
        usage = UsageBreakdown(session_id=session_id, source="session_events")
        turns = 0
        context_usage_pct = None
        context_tokens = None
        usage_source_types = (
            {"usage"}
            if any(_event_type(event) == "usage" for event in event_list)
            else {"completed"}
        )
        for event in event_list:
            payload = _event_payload(event)
            event_type = _event_type(event)
            if event_type in usage_source_types:
                usage = usage.combine(UsageBreakdown.from_payload(payload, source=event_type))
            if event_type == "completed":
                turns += 1
            if event_type == "context_warning":
                pct = _coerce_number(payload.get("usage_pct"))
                if pct is None:
                    used = _coerce_number(payload.get("tokens_used"))
                    budget = _coerce_number(payload.get("budget_tokens"))
                    if used is not None and budget:
                        pct = 100.0 * used / max(1.0, budget)
                context_usage_pct = round(float(pct), 2) if pct is not None else context_usage_pct
                tokens = _coerce_number(payload.get("tokens_used"))
                context_tokens = int(tokens) if tokens is not None else context_tokens
        return cls(
            session_id=session_id or usage.session_id,
            usage=usage,
            turns=turns,
            context_tokens=context_tokens,
            context_usage_pct=context_usage_pct,
        )

    def budget_payload(self, policy: QuotaPolicy | None = None) -> dict[str, Any]:
        payload = self.usage.to_payload()
        payload["turns"] = self.turns
        payload["context_tokens"] = self.context_tokens
        payload["context_usage_pct"] = self.context_usage_pct
        if policy is not None:
            if policy.max_session_tokens is not None:
                payload["max_session_tokens"] = policy.max_session_tokens
                payload["remaining_session_tokens"] = max(
                    0,
                    policy.max_session_tokens - self.usage.total_tokens,
                )
            if policy.max_cost_usd is not None:
                payload["max_cost_usd"] = policy.max_cost_usd
                cost = self.usage.effective_cost_usd
                payload["remaining_cost_usd"] = (
                    round(max(0.0, policy.max_cost_usd - float(cost)), 6)
                    if cost is not None
                    else None
                )
            if policy.max_context_usage_pct is not None:
                payload["max_context_usage_pct"] = policy.max_context_usage_pct
        return payload


class QuotaDecision(BaseModel):
    """Decision produced by quota evaluation."""

    status: QuotaDecisionStatus = "allowed"
    reason: str = ""
    breaches: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[dict[str, Any]] = Field(default_factory=list)
    budget: dict[str, Any] = Field(default_factory=dict)
    fingerprint: str = ""
    mode: QuotaEnforcementMode = "approval"
    stage: str = ""

    @property
    def allowed(self) -> bool:
        return self.status in {"allowed", "warned"}

    @property
    def requires_approval(self) -> bool:
        return self.status == "approval_required"

    def to_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)


class QuotaManager:
    """Evaluate quota usage against a policy."""

    def __init__(self, policy: QuotaPolicy | dict[str, Any] | None = None) -> None:
        if isinstance(policy, QuotaPolicy):
            self.policy = policy
        elif isinstance(policy, dict):
            self.policy = QuotaPolicy.model_validate(policy)
        else:
            self.policy = QuotaPolicy()

    def evaluate(
        self,
        ledger: QuotaLedger,
        *,
        projected_usage: UsageBreakdown | None = None,
        approved_fingerprints: set[str] | None = None,
        stage: str = "",
    ) -> QuotaDecision:
        policy = self.policy
        usage = (
            ledger.usage.combine(projected_usage) if projected_usage is not None else ledger.usage
        )
        effective = QuotaLedger(
            session_id=ledger.session_id,
            turn_id=ledger.turn_id,
            usage=usage,
            turns=ledger.turns,
            context_tokens=ledger.context_tokens,
            context_usage_pct=ledger.context_usage_pct,
        )
        breaches: list[dict[str, Any]] = []
        warnings: list[dict[str, Any]] = []

        if not policy.enabled:
            return QuotaDecision(
                status="allowed",
                reason="quota policy disabled",
                budget=effective.budget_payload(policy),
                mode=policy.enforcement_mode,
                stage=stage,
            )

        total_tokens = usage.total_tokens
        if policy.max_session_tokens is not None:
            threshold = int(policy.max_session_tokens)
            warn_threshold = max(1, int(threshold * policy.warn_at_pct / 100))
            if total_tokens >= threshold:
                breaches.append(
                    _breach(
                        code="token_budget",
                        label="Token budget",
                        severity="critical",
                        detail=f"Session usage totals {total_tokens:,} tokens.",
                        value=total_tokens,
                        threshold=threshold,
                    )
                )
            elif total_tokens >= warn_threshold:
                warnings.append(
                    _breach(
                        code="token_budget_warning",
                        label="Token budget warning",
                        severity="warning",
                        detail=f"Session usage is near the token budget at {total_tokens:,} tokens.",  # noqa: E501
                        value=total_tokens,
                        threshold=warn_threshold,
                    )
                )

        if policy.max_turn_tokens is not None and projected_usage is not None:
            turn_tokens = projected_usage.total_tokens
            if turn_tokens >= policy.max_turn_tokens:
                breaches.append(
                    _breach(
                        code="turn_token_budget",
                        label="Turn token budget",
                        severity="critical",
                        detail=f"Projected turn usage is {turn_tokens:,} tokens.",
                        value=turn_tokens,
                        threshold=policy.max_turn_tokens,
                    )
                )

        cost_usd = usage.effective_cost_usd
        if policy.max_cost_usd is not None and cost_usd is not None:
            warn_cost = policy.max_cost_usd * policy.warn_at_pct / 100
            if cost_usd >= policy.max_cost_usd:
                breaches.append(
                    _breach(
                        code="cost_budget",
                        label="Cost budget",
                        severity="critical",
                        detail=f"Estimated session cost is ${cost_usd:.4f}.",
                        value=round(cost_usd, 6),
                        threshold=policy.max_cost_usd,
                    )
                )
            elif cost_usd >= warn_cost:
                warnings.append(
                    _breach(
                        code="cost_budget_warning",
                        label="Cost budget warning",
                        severity="warning",
                        detail=f"Estimated session cost is near budget at ${cost_usd:.4f}.",
                        value=round(cost_usd, 6),
                        threshold=round(warn_cost, 6),
                    )
                )

        context_pct = ledger.context_usage_pct
        if context_pct is not None:
            approval_pct = policy.max_context_usage_pct or policy.context_approval_pct
            if context_pct >= approval_pct:
                breaches.append(
                    _breach(
                        code="context_budget",
                        label="Context budget",
                        severity="critical",
                        detail=f"Context usage is at {context_pct:.1f}%.",
                        value=round(float(context_pct), 2),
                        threshold=approval_pct,
                    )
                )
            elif context_pct >= policy.context_compaction_pct:
                warnings.append(
                    _breach(
                        code="context_compaction_recommended",
                        label="Context compaction recommended",
                        severity="warning",
                        detail=f"Context usage is at {context_pct:.1f}%; compaction is recommended.",  # noqa: E501
                        value=round(float(context_pct), 2),
                        threshold=policy.context_compaction_pct,
                    )
                )
            elif context_pct >= policy.context_warning_pct:
                warnings.append(
                    _breach(
                        code="context_budget_warning",
                        label="Context budget warning",
                        severity="warning",
                        detail=f"Context usage is at {context_pct:.1f}%.",
                        value=round(float(context_pct), 2),
                        threshold=policy.context_warning_pct,
                    )
                )

        fingerprint = _fingerprint(breaches)
        if fingerprint and approved_fingerprints and fingerprint in approved_fingerprints:
            breaches = []
            fingerprint = ""

        if breaches:
            if policy.enforcement_mode == "pause":
                status: QuotaDecisionStatus = "paused"
                reason = "Quota threshold crossed; runtime paused."
            elif policy.enforcement_mode == "hard_stop":
                status = "blocked"
                reason = "Quota threshold crossed; runtime blocked."
            elif policy.enforcement_mode == "observe":
                status = "warned"
                reason = "Quota threshold crossed in observe mode."
            else:
                status = "approval_required"
                reason = "Quota threshold crossed; operator approval required."
        elif warnings:
            status = "warned"
            reason = "Quota warning threshold crossed."
        else:
            status = "allowed"
            reason = "Quota policy allows runtime."

        return QuotaDecision(
            status=status,
            reason=reason,
            breaches=breaches,
            warnings=warnings,
            budget=effective.budget_payload(policy),
            fingerprint=fingerprint,
            mode=policy.enforcement_mode,
            stage=stage,
        )


__all__ = [
    "QuotaDecision",
    "QuotaDecisionStatus",
    "QuotaEnforcementMode",
    "QuotaLedger",
    "QuotaManager",
    "QuotaPolicy",
    "UsageBreakdown",
]
