"""Operator health policy evaluation for background sessions."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from brain.chat.session_store import SessionStore
from brain.runtime.quota import QuotaLedger, QuotaManager, QuotaPolicy

from .models import BackgroundSessionHealthPolicy, BackgroundSessionRecord
from .store import BackgroundSessionStore


FAILED_TOOL_STATUSES = {"failed", "error", "timeout", "blocked", "denied"}
PROGRESS_EVENT_TYPES = {
    "plan",
    "planning",
    "plan_update",
    "session_plan",
    "step_progress",
    "task_plan",
}
PROGRESS_TEXT_KEYS = (
    "plan",
    "summary_text",
    "description",
    "step",
    "action",
    "message",
    "goal",
    "title",
)
POLICY_METADATA_KEY = "health_policy"
ENFORCEMENT_METADATA_KEY = "health_policy_enforcement"


@dataclass(slots=True)
class HealthPolicyEvaluation:
    policy: BackgroundSessionHealthPolicy
    breaches: list[dict[str, Any]]
    budget: dict[str, Any]
    score: int
    fingerprint: str

    @property
    def should_enforce(self) -> bool:
        return bool(self.policy.enabled and self.breaches)


def default_health_policy() -> BackgroundSessionHealthPolicy:
    return BackgroundSessionHealthPolicy()


def normalize_health_policy(raw: Any) -> BackgroundSessionHealthPolicy:
    if isinstance(raw, BackgroundSessionHealthPolicy):
        return raw
    if isinstance(raw, dict):
        return BackgroundSessionHealthPolicy.model_validate(raw)
    return default_health_policy()


def policy_metadata(
    policy: BackgroundSessionHealthPolicy | dict[str, Any] | None,
) -> dict[str, Any]:
    return normalize_health_policy(policy).model_dump(mode="json", exclude_none=True)


def session_health_policy(record: BackgroundSessionRecord) -> BackgroundSessionHealthPolicy:
    if POLICY_METADATA_KEY not in record.metadata:
        return BackgroundSessionHealthPolicy(enabled=False)
    return normalize_health_policy(record.metadata.get(POLICY_METADATA_KEY))


def health_policy_is_approval_request(
    record: BackgroundSessionRecord, request_id: str | None
) -> bool:
    if not request_id:
        return False
    enforcement = record.metadata.get(ENFORCEMENT_METADATA_KEY)
    if not isinstance(enforcement, dict):
        return False
    return str(enforcement.get("request_id") or "") == str(request_id)


def approved_fingerprint(record: BackgroundSessionRecord) -> str:
    enforcement = record.metadata.get(ENFORCEMENT_METADATA_KEY)
    if not isinstance(enforcement, dict):
        return ""
    return str(enforcement.get("approved_fingerprint") or "")


def _event_value(event: Any, key: str, default: Any = None) -> Any:
    if isinstance(event, dict):
        return event.get(key, default)
    return getattr(event, key, default)


def _event_type(event: Any) -> str:
    return str(_event_value(event, "type", "") or "")


def _event_payload(event: Any) -> dict[str, Any]:
    payload = _event_value(event, "payload", {})
    return dict(payload) if isinstance(payload, dict) else {"value": payload}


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


def _parse_ts(value: str | None) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _progress_signature(event: Any) -> str | None:
    event_type = _event_type(event).strip().lower()
    if event_type not in PROGRESS_EVENT_TYPES and "plan" not in event_type:
        return None
    payload = _event_payload(event)
    for key in PROGRESS_TEXT_KEYS:
        value = payload.get(key)
        if not isinstance(value, str | int | float):
            continue
        text = " ".join(str(value).split()).strip().lower()
        if len(text) >= 12:
            return text
    return None


def _usage_budget(events: list[Any]) -> dict[str, Any]:
    ledger = QuotaLedger.from_events(events)
    budget = ledger.budget_payload()
    return {
        "input_tokens": budget.get("input_tokens", 0),
        "output_tokens": budget.get("output_tokens", 0),
        "cache_read_tokens": budget.get("cache_read_tokens", 0),
        "cache_creation_tokens": budget.get("cache_creation_tokens", 0),
        "total_tokens": budget.get("total_tokens", 0),
        "cost_usd": budget.get("cost_usd") or budget.get("estimated_cost_usd"),
        "context_usage_pct": budget.get("context_usage_pct"),
    }


def _tool_name(row: dict[str, Any]) -> str:
    return str(row.get("tool_name") or row.get("name") or "").strip()


def _tool_status(row: dict[str, Any]) -> str:
    return str(row.get("status") or "").strip().lower()


def _has_progress_evidence(
    *,
    checkpoints: list[Any],
    artifacts: list[Any],
    tool_calls: list[dict[str, Any]],
) -> bool:
    evidence_checkpoints = [
        row
        for row in checkpoints
        if str(getattr(row, "checkpoint_type", "") or "").lower()
        not in {"queued", "start", "approval", "policy_pause", "health_policy"}
    ]
    completed_tools = [
        row for row in tool_calls if _tool_status(row) in {"ok", "success", "completed"}
    ]
    return bool(evidence_checkpoints or artifacts or completed_tools)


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


def evaluate_health_policy(
    *,
    record: BackgroundSessionRecord,
    bg_store: BackgroundSessionStore,
    session_store: SessionStore,
    observation_store: Any,
    now: datetime | None = None,
) -> HealthPolicyEvaluation:
    policy = session_health_policy(record)
    current = now or datetime.now(timezone.utc)
    events = session_store.list_events(record.session_id, limit=500)
    tool_calls = observation_store.list_tool_calls(limit=120, session_id=record.session_id)
    checkpoints = bg_store.list_checkpoints(record.session_id, limit=50)
    artifacts = bg_store.list_artifacts(record.session_id, limit=50)
    usage = _usage_budget(events)
    quota_policy = QuotaPolicy.from_health_policy(policy)
    quota_ledger = QuotaLedger.from_events(events, session_id=record.session_id)
    quota_decision = QuotaManager(quota_policy).evaluate(
        quota_ledger,
        approved_fingerprints={approved_fingerprint(record)}
        if approved_fingerprint(record)
        else set(),
        stage="background_health",
    )
    breaches: list[dict[str, Any]] = []

    started_at = _parse_ts(record.started_at) or _parse_ts(record.created_at)
    runtime_minutes = None
    if started_at is not None:
        runtime_minutes = max(0.0, (current - started_at).total_seconds() / 60)
    if (
        policy.max_runtime_minutes is not None
        and runtime_minutes is not None
        and runtime_minutes >= policy.max_runtime_minutes
    ):
        breaches.append(
            _breach(
                code="runtime_budget",
                label="Runtime budget",
                severity="critical",
                detail=f"Runtime is {runtime_minutes:.1f} minutes.",
                value=round(runtime_minutes, 2),
                threshold=policy.max_runtime_minutes,
            )
        )

    breaches.extend(quota_decision.breaches)
    if policy.escalate_on_warning:
        breaches.extend(quota_decision.warnings)

    loop_warnings = sum(1 for event in events if _event_type(event) == "loop_warning")
    if policy.max_loop_warnings is not None and loop_warnings >= policy.max_loop_warnings:
        breaches.append(
            _breach(
                code="loop_budget",
                label="Loop budget",
                severity="critical",
                detail=f"{loop_warnings} loop warning(s) recorded.",
                value=loop_warnings,
                threshold=policy.max_loop_warnings,
            )
        )

    failed_tool_calls = [row for row in tool_calls if _tool_status(row) in FAILED_TOOL_STATUSES]
    if (
        policy.max_failed_tool_calls is not None
        and len(failed_tool_calls) >= policy.max_failed_tool_calls
    ):
        failed_names = sorted({_tool_name(row) or "tool" for row in failed_tool_calls})[:3]
        breaches.append(
            _breach(
                code="failed_tool_budget",
                label="Failed tool budget",
                severity="critical",
                detail=f"{len(failed_tool_calls)} failed tool call(s): {', '.join(failed_names)}.",
                value=len(failed_tool_calls),
                threshold=policy.max_failed_tool_calls,
            )
        )

    tool_latencies = [
        int(latency)
        for row in tool_calls
        if (latency := _coerce_number(row.get("latency_ms"))) is not None
    ]
    max_tool_latency_ms = max(tool_latencies) if tool_latencies else None
    if (
        policy.max_tool_latency_ms is not None
        and max_tool_latency_ms is not None
        and max_tool_latency_ms >= policy.max_tool_latency_ms
    ):
        breaches.append(
            _breach(
                code="tool_latency_budget",
                label="Tool latency budget",
                severity="critical",
                detail=f"Slowest recent tool call took {max_tool_latency_ms}ms.",
                value=max_tool_latency_ms,
                threshold=policy.max_tool_latency_ms,
            )
        )

    progress_counts: dict[str, int] = {}
    for event in events[-80:]:
        signature = _progress_signature(event)
        if signature is None:
            continue
        progress_counts[signature] = progress_counts.get(signature, 0) + 1
    repeated_plan_count = max(progress_counts.values()) if progress_counts else 0
    if (
        policy.max_repeated_plan_events is not None
        and repeated_plan_count >= policy.max_repeated_plan_events
    ):
        breaches.append(
            _breach(
                code="repeated_plan_budget",
                label="Repeated plan budget",
                severity="critical",
                detail=f"Similar plan/progress text repeated {repeated_plan_count} times.",
                value=repeated_plan_count,
                threshold=policy.max_repeated_plan_events,
            )
        )

    has_evidence = _has_progress_evidence(
        checkpoints=checkpoints,
        artifacts=artifacts,
        tool_calls=tool_calls,
    )
    if (
        policy.max_events_without_evidence is not None
        and len(events) >= policy.max_events_without_evidence
        and not has_evidence
    ):
        breaches.append(
            _breach(
                code="no_evidence_budget",
                label="No-evidence budget",
                severity="critical",
                detail=(
                    f"{len(events)} runtime events recorded without checkpoints, "
                    "artifacts, or completed tools."
                ),
                value=len(events),
                threshold=policy.max_events_without_evidence,
            )
        )

    score = max(0, 100 - 35 * len([row for row in breaches if row["severity"] == "critical"]))
    if policy.min_score is not None and score <= policy.min_score and breaches:
        breaches.append(
            _breach(
                code="health_score_budget",
                label="Health score budget",
                severity="critical",
                detail=f"Health score is {score}/100.",
                value=score,
                threshold=policy.min_score,
            )
        )

    if not policy.escalate_on_warning:
        breaches = [row for row in breaches if row["severity"] == "critical"]

    fingerprint = _fingerprint(breaches)
    if fingerprint and fingerprint == approved_fingerprint(record):
        breaches = []

    budget = {
        **usage,
        "runtime_minutes": round(runtime_minutes, 2) if runtime_minutes is not None else None,
        "events": len(events),
        "tool_calls": len(tool_calls),
        "failed_tool_calls": len(failed_tool_calls),
        "loop_warnings": loop_warnings,
        "max_tool_latency_ms": max_tool_latency_ms,
        "has_progress_evidence": has_evidence,
    }
    return HealthPolicyEvaluation(
        policy=policy,
        breaches=breaches,
        budget=budget,
        score=score,
        fingerprint=fingerprint,
    )
