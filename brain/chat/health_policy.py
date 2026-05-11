"""Operator health policy enforcement for ``sb chat`` sessions."""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

from brain.agent_runtime.policy import PermissionPolicy
from brain.context.compaction import estimate_messages_tokens
from brain.runtime.quota import QuotaLedger, QuotaManager, QuotaPolicy, UsageBreakdown

ChatHealthPolicyAction = Literal["approval", "pause"]
ChatHealthGateStatus = Literal["ready", "observing", "awaiting_approval", "paused"]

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


class ChatHealthPolicy(BaseModel):
    """Operator policy for enforcing chat health and budget thresholds."""

    enabled: bool = True
    action: ChatHealthPolicyAction = "approval"
    min_score: int | None = Field(default=35, ge=0, le=100)
    max_runtime_minutes: int | None = Field(default=120, ge=1, le=10080)
    max_total_tokens: int | None = Field(default=100_000, ge=1)
    max_cost_usd: float | None = Field(default=5.0, ge=0.0)
    max_context_usage_pct: float | None = Field(default=95.0, ge=0.0, le=100.0)
    max_failed_tool_calls: int | None = Field(default=3, ge=1)
    max_loop_warnings: int | None = Field(default=3, ge=1)
    max_repeated_plan_events: int | None = Field(default=3, ge=1)
    max_tool_latency_ms: int | None = Field(default=60_000, ge=1)
    max_turns_without_evidence: int | None = Field(default=8, ge=1)
    escalate_on_warning: bool = False


@dataclass(slots=True)
class ChatHealthEvaluation:
    policy: ChatHealthPolicy
    breaches: list[dict[str, Any]]
    budget: dict[str, Any]
    score: int
    fingerprint: str

    @property
    def should_enforce(self) -> bool:
        return bool(self.policy.enabled and self.breaches)


def default_chat_health_policy() -> ChatHealthPolicy:
    return ChatHealthPolicy()


def normalize_chat_health_policy(raw: Any) -> ChatHealthPolicy:
    if isinstance(raw, ChatHealthPolicy):
        return raw
    if isinstance(raw, dict):
        return ChatHealthPolicy.model_validate(raw)
    return default_chat_health_policy()


def chat_health_policy_pattern(session_id: str, fingerprint: str) -> str:
    source = {
        "kind": "chat_health_policy",
        "session_id": str(session_id or ""),
        "fingerprint": str(fingerprint or ""),
    }
    encoded = json.dumps(source, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return f"healthsha:{hashlib.sha256(encoded.encode('utf-8')).hexdigest()[:40]}"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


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


def _progress_signature(event: Any) -> str | None:
    event_type = str(getattr(event, "type", "") or "").strip().lower()
    if event_type not in PROGRESS_EVENT_TYPES and "plan" not in event_type:
        return None
    payload = getattr(event, "payload", {}) or {}
    if not isinstance(payload, dict):
        return None
    for key in PROGRESS_TEXT_KEYS:
        value = payload.get(key)
        if not isinstance(value, str | int | float):
            continue
        text = " ".join(str(value).split()).strip().lower()
        if len(text) >= 12:
            return text
    return None


def _tool_terminal_events(turn_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for row in turn_rows:
        raw = row.get("tool_summary_json") or []
        if not isinstance(raw, list):
            continue
        requested_by_id = {
            str(item.get("call_id") or "")
            for item in raw
            if str(item.get("status") or "").lower() == "requested"
        }
        for item in raw:
            status = str(item.get("status") or "").lower()
            if status == "requested":
                continue
            event = dict(item)
            event["turn_id"] = row.get("turn_id")
            events.append(event)
        completed_ids = {
            str(item.get("call_id") or "")
            for item in raw
            if str(item.get("status") or "").lower() in {"completed", "success"}
        }
        failed_pending = requested_by_id - completed_ids
        for call_id in failed_pending:
            matching = next(
                (
                    item
                    for item in raw
                    if str(item.get("call_id") or "") == call_id
                    and str(item.get("status") or "").lower() in FAILED_TOOL_STATUSES
                ),
                None,
            )
            if matching is not None:
                event = dict(matching)
                event["turn_id"] = row.get("turn_id")
                events.append(event)
    return events


def _latest_event_summary(events: list[Any]) -> dict[str, Any] | None:
    if not events:
        return None
    event = events[-1]
    payload = getattr(event, "payload", {}) or {}
    summary = ""
    if isinstance(payload, dict):
        summary = str(
            payload.get("summary_text")
            or payload.get("message")
            or payload.get("reason")
            or payload.get("status")
            or ""
        )
    return {
        "event_id": getattr(event, "event_id", None),
        "type": str(getattr(event, "type", "") or ""),
        "ts": str(getattr(event, "ts", "") or ""),
        "summary": summary[:240],
    }


class ChatHealthMonitor:
    """Stateful local health gate for an interactive ``sb chat`` session."""

    def __init__(
        self,
        *,
        policy: ChatHealthPolicy | dict[str, Any] | None,
        session_store: Any,
        approval_policy: PermissionPolicy,
        context_max_tokens: int,
        agent_id: str = "sb_chat",
        person_id: str = "local_operator",
    ) -> None:
        self.policy = normalize_chat_health_policy(policy)
        self.session_store = session_store
        self.approval_policy = approval_policy
        self.context_max_tokens = max(1, int(context_max_tokens or 1))
        self.agent_id = agent_id
        self.person_id = person_id
        self.session_id = ""
        self.started_at = datetime.now(timezone.utc)
        self.status: ChatHealthGateStatus = "observing" if not self.policy.enabled else "ready"
        self.request_id: str | None = None
        self.pending_fingerprint = ""
        self.approved_fingerprints: set[str] = set()
        self.last_evaluation: ChatHealthEvaluation | None = None
        self.last_enforcement: dict[str, Any] | None = None
        self._lock = threading.Lock()
        self._loop_warning_count = 0

    def start_session(self, session_id: str) -> None:
        self.session_id = session_id
        self.started_at = datetime.now(timezone.utc)
        self.status = "observing" if not self.policy.enabled else "ready"
        self._append_event(
            "health_policy",
            {
                "status": self.status,
                "policy": self.policy.model_dump(mode="json", exclude_none=True),
            },
        )

    def status_label(self) -> str:
        if self.last_evaluation is None:
            score = 100
        else:
            score = self.last_evaluation.score
        if self.status == "awaiting_approval":
            return f"approval:{score}"
        if self.status == "paused":
            return f"paused:{score}"
        if self.status == "observing":
            return f"observe:{score}"
        return f"ok:{score}"

    def record_loop_warning(self, payload: dict[str, Any]) -> None:
        with self._lock:
            self._loop_warning_count += 1
            count = self._loop_warning_count
        self._append_event(
            "loop_warning",
            {
                **dict(payload),
                "count": count,
                "source": "chat_repl",
            },
        )

    def record_context_warning(self, warning: Any) -> None:
        usage_pct = getattr(warning, "usage_pct", None)
        if usage_pct is None and isinstance(warning, dict):
            usage_pct = warning.get("usage_pct")
        payload = {
            "source": "chat_repl",
            "usage_pct": usage_pct,
            "warning": str(warning),
        }
        self._append_event("context_warning", payload)

    def should_cancel_after_loop_warning(self) -> bool:
        if not self.policy.enabled or self.policy.max_loop_warnings is None:
            return False
        return self._loop_warning_count >= self.policy.max_loop_warnings

    def sync_external_resolution(self) -> None:
        if self.status != "awaiting_approval" or not self.request_id:
            return
        row = self.approval_policy.get_request(self.request_id)
        if row is None:
            return
        status = str(row.get("status") or "")
        if status == "approved":
            self.approved_fingerprints.add(self.pending_fingerprint)
            self.status = "ready"
            self._record_policy_decision(
                action="approval_resolved",
                status="approved",
                request_id=self.request_id,
            )
            self.request_id = None
            self.pending_fingerprint = ""
        elif status in {"denied", "expired"}:
            self.status = "paused"
            self._record_policy_decision(
                action="approval_resolved",
                status=status,
                request_id=self.request_id,
            )
            self.request_id = None

    def resolve_pending(self, *, approve: bool) -> tuple[bool, str]:
        if not self.request_id:
            return False, "No pending health approval request."
        ok, message = self.approval_policy.resolve_approval(
            self.request_id,
            approve=approve,
            scope="agent",
            persist_rule=False,
        )
        if ok:
            self.sync_external_resolution()
        return ok, message

    def resume_once(self, state: Any, transport: Any) -> ChatHealthEvaluation:
        evaluation = self.evaluate(state, transport)
        if evaluation.fingerprint:
            self.approved_fingerprints.add(evaluation.fingerprint)
        self.status = "ready" if self.policy.enabled else "observing"
        self.request_id = None
        self.pending_fingerprint = ""
        self._record_policy_decision(
            action="manual_resume",
            status="approved_once",
            breaches=evaluation.breaches,
            fingerprint=evaluation.fingerprint,
            budget=evaluation.budget,
            score=evaluation.score,
        )
        return evaluation

    def set_observe_only(self) -> None:
        self.policy = self.policy.model_copy(update={"enabled": False})
        self.status = "observing"
        self.request_id = None
        self.pending_fingerprint = ""
        self._record_policy_decision(
            action="observe_only",
            status="observing",
            policy=self.policy.model_dump(mode="json", exclude_none=True),
        )

    def evaluate(self, state: Any, transport: Any) -> ChatHealthEvaluation:
        evaluation = evaluate_chat_health(
            policy=self.policy,
            session_id=self.session_id,
            started_at=self.started_at,
            session_store=self.session_store,
            turn_journal=getattr(transport, "journal", None),
            state=state,
            context_max_tokens=self.context_max_tokens,
            approved_fingerprints=self.approved_fingerprints,
        )
        self.last_evaluation = evaluation
        return evaluation

    def enforce_if_needed(
        self,
        state: Any,
        transport: Any,
        *,
        stage: str,
    ) -> tuple[bool, ChatHealthEvaluation]:
        self.sync_external_resolution()
        evaluation = self.evaluate(state, transport)
        if not self.policy.enabled:
            self.status = "observing"
            return True, evaluation
        if self.status in {"awaiting_approval", "paused"}:
            return False, evaluation
        if not evaluation.should_enforce:
            self.status = "ready"
            return True, evaluation
        if evaluation.fingerprint in self.approved_fingerprints:
            self.status = "ready"
            return True, evaluation

        if self.policy.action == "pause":
            self.status = "paused"
            self.pending_fingerprint = evaluation.fingerprint
            self.last_enforcement = self._enforcement_payload(
                action="pause",
                stage=stage,
                evaluation=evaluation,
            )
            self._record_policy_decision(**self.last_enforcement)
            self._append_checkpoint("paused", evaluation, resume_cursor=evaluation.fingerprint)
            return False, evaluation

        request_id = self._ensure_approval_request(evaluation, stage=stage)
        self.status = "awaiting_approval"
        self.request_id = request_id
        self.pending_fingerprint = evaluation.fingerprint
        self.last_enforcement = self._enforcement_payload(
            action="approval",
            stage=stage,
            evaluation=evaluation,
            request_id=request_id,
        )
        self._append_event(
            "approval_required",
            {
                "request_id": request_id,
                "reason": "Chat health policy threshold crossed.",
                "policy": self.policy.model_dump(mode="json", exclude_none=True),
                "breaches": evaluation.breaches,
                "fingerprint": evaluation.fingerprint,
                "stage": stage,
            },
        )
        self._record_policy_decision(**self.last_enforcement)
        self._append_checkpoint("awaiting_approval", evaluation, resume_cursor=request_id)
        return False, evaluation

    def snapshot(self, state: Any, transport: Any) -> dict[str, Any]:
        self.sync_external_resolution()
        evaluation = self.evaluate(state, transport)
        events = (
            self.session_store.list_events(self.session_id, limit=200) if self.session_id else []
        )
        latest_safe_point = None
        try:
            points = self.session_store.list_resume_points(self.session_id, limit=1)
            latest_safe_point = points[0] if points else None
        except Exception:
            latest_safe_point = None
        last_tool = None
        recent_turns = _session_turn_rows(getattr(transport, "journal", None), self.session_id)
        tool_events = _tool_terminal_events(recent_turns)
        if tool_events:
            last_tool = tool_events[0]
        return {
            "session_id": self.session_id,
            "status": self.status,
            "score": evaluation.score,
            "tone": _tone(self.status, evaluation),
            "summary": _summary(self.status, evaluation),
            "risk_flags": evaluation.breaches,
            "budget": evaluation.budget,
            "policy": {
                "health": self.policy.model_dump(mode="json", exclude_none=True),
                "enforcement": self.last_enforcement,
            },
            "last_event": _latest_event_summary(events),
            "last_tool": last_tool,
            "approvals": {
                "request_id": self.request_id,
                "pending_fingerprint": self.pending_fingerprint,
                "approved_fingerprints": sorted(self.approved_fingerprints),
            },
            "recovery": {
                "hint": _recovery_hint(self.status, evaluation, self.request_id),
                "safe_point": latest_safe_point,
            },
            "memory": {
                "scope": "session+durable"
                if getattr(getattr(state, "cost_tracker", None), "turns", 0) >= 0
                else "session",
                "provenance": {
                    "session_id": self.session_id,
                    "source": "sb chat",
                    "timestamp": _utc_now(),
                },
            },
        }

    def _ensure_approval_request(self, evaluation: ChatHealthEvaluation, *, stage: str) -> str:
        if self.request_id and self.pending_fingerprint == evaluation.fingerprint:
            row = self.approval_policy.get_request(self.request_id)
            if row is not None and str(row.get("status") or "") == "pending":
                return self.request_id
        pattern = chat_health_policy_pattern(self.session_id, evaluation.fingerprint)
        return self.approval_policy.create_approval_request(
            session_id=self.session_id,
            agent_id=self.agent_id,
            tool_name="chat_health_policy",
            person_id=self.person_id,
            payload={
                "pattern": pattern,
                "reason": "Chat health policy threshold crossed.",
                "subject": "Chat health policy",
                "display": f"Resume chat session {self.session_id} after health-risk breach",
                "session_id": self.session_id,
                "stage": stage,
                "fingerprint": evaluation.fingerprint,
                "breaches": evaluation.breaches,
                "budget": evaluation.budget,
                "score": evaluation.score,
                "policy": self.policy.model_dump(mode="json", exclude_none=True),
            },
        )

    def _enforcement_payload(
        self,
        *,
        action: str,
        stage: str,
        evaluation: ChatHealthEvaluation,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        payload = {
            "action": action,
            "stage": stage,
            "status": "awaiting_approval" if action == "approval" else "paused",
            "breaches": evaluation.breaches,
            "budget": evaluation.budget,
            "score": evaluation.score,
            "fingerprint": evaluation.fingerprint,
            "policy": self.policy.model_dump(mode="json", exclude_none=True),
        }
        if request_id:
            payload["request_id"] = request_id
        return payload

    def _record_policy_decision(self, **payload: Any) -> None:
        enriched = {
            "decision_type": "chat_health_policy",
            "session_id": self.session_id,
            "ts": _utc_now(),
            **payload,
        }
        self.last_enforcement = enriched
        self._append_event("policy_decision", enriched)

    def _append_checkpoint(
        self,
        status: str,
        evaluation: ChatHealthEvaluation,
        *,
        resume_cursor: str | None,
    ) -> None:
        first = evaluation.breaches[0] if evaluation.breaches else {}
        self._append_event(
            "session_checkpoint",
            {
                "checkpoint_type": "health_policy",
                "status": status,
                "summary_text": str(first.get("detail") or "Health policy checkpoint."),
                "resume_cursor": resume_cursor,
                "continuity": {
                    "health_score": evaluation.score,
                    "risk_flags": evaluation.breaches,
                    "budget": evaluation.budget,
                },
            },
        )

    def _append_event(self, event_type: str, payload: dict[str, Any]) -> None:
        if not self.session_id:
            return
        try:
            self.session_store.append_event(self.session_id, event_type, payload)
        except Exception:
            pass


def evaluate_chat_health(
    *,
    policy: ChatHealthPolicy,
    session_id: str,
    started_at: datetime,
    session_store: Any,
    turn_journal: Any,
    state: Any,
    context_max_tokens: int,
    approved_fingerprints: set[str],
) -> ChatHealthEvaluation:
    events = session_store.list_events(session_id, limit=500) if session_id else []
    turn_rows = _session_turn_rows(turn_journal, session_id)
    cost_summary = (
        state.cost_tracker.summary() if getattr(state, "cost_tracker", None) is not None else None
    )
    total_input_tokens = int(
        getattr(cost_summary, "total_input_tokens", 0)
        if cost_summary is not None
        else sum(int(row.get("input_tokens") or 0) for row in turn_rows)
    )
    total_output_tokens = int(
        getattr(cost_summary, "total_output_tokens", 0)
        if cost_summary is not None
        else sum(int(row.get("output_tokens") or 0) for row in turn_rows)
    )
    cost_usd = (
        float(getattr(cost_summary, "total_cost_usd", 0.0)) if cost_summary is not None else None
    )
    history = getattr(state, "history", None) or []
    context_tokens = estimate_messages_tokens(history)
    context_usage_pct = round(100 * context_tokens / max(1, int(context_max_tokens)), 2)
    runtime_minutes = max(
        0.0,
        (datetime.now(timezone.utc) - started_at.astimezone(timezone.utc)).total_seconds() / 60,
    )
    tool_events = _tool_terminal_events(turn_rows)
    failed_tool_calls = [
        row for row in tool_events if str(row.get("status") or "").lower() in FAILED_TOOL_STATUSES
    ]
    tool_latencies = [
        int(latency)
        for row in tool_events
        if (latency := _coerce_number(row.get("latency_ms"))) is not None
    ]
    max_tool_latency_ms = max(tool_latencies) if tool_latencies else None
    loop_warnings = sum(1 for event in events if str(getattr(event, "type", "")) == "loop_warning")
    progress_counts: dict[str, int] = {}
    for event in events[-80:]:
        signature = _progress_signature(event)
        if signature is not None:
            progress_counts[signature] = progress_counts.get(signature, 0) + 1
    repeated_plan_count = max(progress_counts.values()) if progress_counts else 0
    turns_without_evidence = _turns_without_evidence(turn_rows)

    breaches: list[dict[str, Any]] = []
    quota_policy = QuotaPolicy.from_health_policy(policy)
    quota_ledger = QuotaLedger.from_usage(
        UsageBreakdown(
            input_tokens=total_input_tokens,
            output_tokens=total_output_tokens,
            cost_usd=round(cost_usd, 8) if cost_usd is not None else None,
            estimated_cost_usd=round(cost_usd, 8) if cost_usd is not None else None,
            session_id=session_id,
            source="chat_health",
        ),
        session_id=session_id,
        turns=len(turn_rows),
        context_tokens=context_tokens,
        context_usage_pct=context_usage_pct,
    )
    quota_decision = QuotaManager(quota_policy).evaluate(
        quota_ledger,
        approved_fingerprints=approved_fingerprints,
        stage="chat_health",
    )
    breaches.extend(quota_decision.breaches)
    if policy.escalate_on_warning:
        breaches.extend(quota_decision.warnings)
    if policy.max_runtime_minutes is not None and runtime_minutes >= policy.max_runtime_minutes:
        breaches.append(
            _breach(
                code="runtime_budget",
                label="Runtime budget",
                severity="critical",
                detail=f"Session runtime is {runtime_minutes:.1f} minutes.",
                value=round(runtime_minutes, 2),
                threshold=policy.max_runtime_minutes,
            )
        )
    total_tokens = total_input_tokens + total_output_tokens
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
    if (
        policy.max_failed_tool_calls is not None
        and len(failed_tool_calls) >= policy.max_failed_tool_calls
    ):
        names = sorted({str(row.get("name") or "tool") for row in failed_tool_calls})[:3]
        breaches.append(
            _breach(
                code="failed_tool_budget",
                label="Failed tool budget",
                severity="critical",
                detail=f"{len(failed_tool_calls)} failed tool call(s): {', '.join(names)}.",
                value=len(failed_tool_calls),
                threshold=policy.max_failed_tool_calls,
            )
        )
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
    if (
        policy.max_turns_without_evidence is not None
        and turns_without_evidence >= policy.max_turns_without_evidence
    ):
        breaches.append(
            _breach(
                code="no_evidence_budget",
                label="No-evidence budget",
                severity="critical",
                detail=f"{turns_without_evidence} recent turn(s) completed without tool or retrieval evidence.",  # noqa: E501
                value=turns_without_evidence,
                threshold=policy.max_turns_without_evidence,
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
    if fingerprint and fingerprint in approved_fingerprints:
        breaches = []

    budget = {
        "runtime_minutes": round(runtime_minutes, 2),
        "input_tokens": total_input_tokens,
        "output_tokens": total_output_tokens,
        "total_tokens": total_tokens,
        "cost_usd": round(cost_usd, 6) if cost_usd is not None else None,
        "context_tokens": context_tokens,
        "context_usage_pct": context_usage_pct,
        "turns": len(turn_rows),
        "turns_without_evidence": turns_without_evidence,
        "tool_calls": len(tool_events),
        "failed_tool_calls": len(failed_tool_calls),
        "loop_warnings": loop_warnings,
        "repeated_plan_events": repeated_plan_count,
        "max_tool_latency_ms": max_tool_latency_ms,
    }
    return ChatHealthEvaluation(
        policy=policy,
        breaches=breaches,
        budget=budget,
        score=score,
        fingerprint=fingerprint,
    )


def _session_turn_rows(turn_journal: Any, session_id: str) -> list[dict[str, Any]]:
    if turn_journal is None or not session_id:
        return []
    if hasattr(turn_journal, "query_session_recent"):
        return list(turn_journal.query_session_recent(session_id, limit=500))
    rows = (
        list(turn_journal.query_recent(limit=500)) if hasattr(turn_journal, "query_recent") else []
    )
    return [row for row in rows if str(row.get("session_id") or "") == session_id]


def _turns_without_evidence(turn_rows: list[dict[str, Any]]) -> int:
    count = 0
    for row in turn_rows[:20]:
        tools = row.get("tool_summary_json") or []
        has_completed_tool = any(
            str(item.get("status") or "").lower() in {"completed", "success"}
            for item in tools
            if isinstance(item, dict)
        )
        has_tokens = int(row.get("output_tokens") or 0) > 0
        if not has_completed_tool and not has_tokens:
            count += 1
    return count


def _tone(status: str, evaluation: ChatHealthEvaluation) -> str:
    if status in {"paused", "awaiting_approval"}:
        return "bad"
    if evaluation.breaches:
        return "warn"
    if evaluation.score >= 80:
        return "good"
    return "neutral"


def _summary(status: str, evaluation: ChatHealthEvaluation) -> str:
    if status == "awaiting_approval":
        return "Waiting for operator approval."
    if status == "paused":
        return "Paused by operator health policy."
    if status == "observing":
        return "Observe-only health policy."
    if evaluation.breaches:
        first = evaluation.breaches[0]
        return str(first.get("detail") or first.get("label") or "Health risk detected.")
    return "Health policy ready."


def _recovery_hint(
    status: str,
    evaluation: ChatHealthEvaluation,
    request_id: str | None,
) -> str:
    if status == "awaiting_approval":
        return (
            f"Approve {request_id} in Approvals or run /health approve."
            if request_id
            else "Resolve the pending approval."
        )
    if status == "paused":
        return "Run /health resume to approve the current risk fingerprint once, or /health observe to disable enforcement."  # noqa: E501
    if evaluation.breaches:
        return "Inspect /health risks before continuing."
    return "No recovery action needed."
