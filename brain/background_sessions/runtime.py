"""Runtime helpers for durable background agent sessions."""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import threading
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from brain.agent.agentic import AgenticRuntime
from brain.agent_runtime.policy import PermissionPolicy
from brain.chat.session_store import SessionStore
from brain.kernel.run_context import RunContext
from brain.memory.review_queue import MemoryReviewQueueStore
from brain.superpowers.context import build_superpowers_context
from brain.superpowers.environment_snapshot import build_environment_snapshot
from brain.superpowers.worker_policy import SuperpowerWorkerPolicy, load_worker_policy
from brain.tasks.planner import TaskPlanner
from brain.tasks.workspaces import TaskWorkspaceManager

from .agent_traces import record_background_session_checkpoint_trace
from .bridges import (
    ExternalBridgeAdapter,
    ExternalBridgeStep,
    normalize_codex_approval_mode,
)
from .health_policy import (
    ENFORCEMENT_METADATA_KEY,
    POLICY_METADATA_KEY,
    evaluate_health_policy,
    health_policy_is_approval_request,
    policy_metadata,
)
from .models import (
    BackgroundSessionArtifact,
    BackgroundSessionCheckpoint,
    BackgroundSessionRecord,
    BackgroundSessionStartRequest,
)
from .registry import get_engine_registry
from .sleep_time import is_sleep_time_session, run_sleep_time_pass
from .store import BackgroundSessionStore, process_is_alive
from .tracing import child_traceparent, traceparent_for_session

if TYPE_CHECKING:
    from brain.serve.services import ServeServices


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _truncate(text: str, limit: int = 1000) -> str:
    cleaned = str(text or "").strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(1, limit - 1)].rstrip() + "…"


def _load_bridge_worker_policy() -> SuperpowerWorkerPolicy:
    try:
        return load_worker_policy()
    except Exception:
        return SuperpowerWorkerPolicy()


def _effective_codex_approval_mode(record: BackgroundSessionRecord) -> str:
    policy = _load_bridge_worker_policy()
    return normalize_codex_approval_mode(
        record.approval_mode or policy.safety.codex_default_approval_mode
    )


def _effective_claude_permission_mode(record: BackgroundSessionRecord) -> str:
    policy = _load_bridge_worker_policy()
    return (record.permission_mode or policy.safety.claude_default_permission_mode).strip()


def _bridge_context_for_record(
    record: BackgroundSessionRecord,
) -> tuple[str, dict[str, Any] | None]:
    policy = _load_bridge_worker_policy()
    parts: list[str] = []
    resume_context = _resume_context_text(record)
    if resume_context:
        parts.append(f"[Resume context]\n{resume_context}")

    environment_payload: dict[str, Any] | None = None
    if policy.context.include_environment_snapshot:
        snapshot = build_environment_snapshot(
            record.cwd or Path.cwd(),
            max_chars=policy.context.environment_snapshot_max_chars,
        )
        parts.append(snapshot.text)
        if policy.trace.persist_environment_snapshot:
            environment_payload = {
                **snapshot.payload,
                "truncated": snapshot.truncated,
                "max_chars": policy.context.environment_snapshot_max_chars,
            }

    if not bool(record.metadata.get("no_context")) and policy.context.include_vault_context:
        topic = str(record.metadata.get("context_topic") or record.goal)
        parts.append(
            build_superpowers_context(
                topic,
                top_k=int(record.top_k or 8),
                include_workspace_context=policy.context.include_workspace_context,
                max_chars=policy.context.max_context_chars,
            )
        )

    context = "\n\n".join(part for part in parts if part.strip())
    if len(context) > policy.context.max_context_chars:
        context = context[: max(1, policy.context.max_context_chars - 32)].rstrip()
        context += "\n... worker context truncated ..."
        if environment_payload is not None:
            environment_payload["combined_context_truncated"] = True
            environment_payload["combined_context_max_chars"] = policy.context.max_context_chars
    return context, environment_payload


def _bridge_engine_payload(
    adapter: ExternalBridgeAdapter,
    record: BackgroundSessionRecord,
    result: Any,
    environment_payload: dict[str, Any] | None,
) -> dict[str, object]:
    payload = adapter.checkpoint(record, result)
    if environment_payload is not None:
        payload["environment_snapshot"] = environment_payload
    return payload


def _parse_iso_datetime(value: str | None) -> datetime | None:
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


def _is_expired(record: BackgroundSessionRecord) -> bool:
    expires_at = _parse_iso_datetime(record.expires_at)
    return expires_at is not None and expires_at <= datetime.now(timezone.utc)


def _coerce_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _coerce_string_list(value: Any) -> list[str] | None:
    if not isinstance(value, list):
        return None
    cleaned = [str(item).strip() for item in value if str(item).strip()]
    return list(dict.fromkeys(cleaned)) or None


def _session_traceparent(record: BackgroundSessionRecord) -> str:
    stored = str(record.metadata.get("traceparent") or "").strip()
    return stored or traceparent_for_session(record.session_id)


def _session_state_payload(record: BackgroundSessionRecord) -> dict[str, Any]:
    return {
        "session_id": record.session_id,
        "provider": record.provider,
        "model": record.model,
        "agent_profile": record.agent_profile,
        "permission_mode": record.permission_mode,
        "approval_mode": record.approval_mode,
        "think_level": record.think_level,
        "engine": record.engine,
        "runner_kind": record.runner_kind,
        "status": record.status,
        "approval_request_id": record.approval_request_id,
        "workspace_id": record.workspace_id,
        "task_graph_id": record.task_graph_id,
        "process_id": record.process_id,
        "attempt_count": record.attempt_count,
        "max_retries": record.max_retries,
        "expires_at": record.expires_at,
        "parent_session_id": record.parent_session_id,
        "branch_source_event_id": record.branch_source_event_id,
        "branch_resume_cursor": record.branch_resume_cursor,
        "last_heartbeat_at": record.last_heartbeat_at,
        "last_error": record.last_error,
        "updated_at": record.updated_at,
        "ended_at": record.ended_at,
        "resume_context": record.metadata.get("resume_context"),
        "traceparent": _session_traceparent(record),
        "sandbox_mode": (
            "workspace_prepared"
            if record.workspace_id
            else "best_effort_local"
            if _write_capable(record)
            else "none"
        ),
    }


def _write_capable(record: BackgroundSessionRecord) -> bool:
    if record.engine == "codex":
        return _effective_codex_approval_mode(record) in {"auto-edit", "full-auto"}
    if record.engine == "claude":
        mode = _effective_claude_permission_mode(record).lower()
        return mode not in {"", "plan", "read-only", "readonly"}
    if record.runner_kind == "agentic":
        return True
    return (record.permission_mode or "").strip().lower() not in {"", "ask", "plan", "read_only"}


def _approval_pattern(record: BackgroundSessionRecord) -> str:
    base = ["background-session", record.engine, record.runner_kind, record.goal]
    if record.engine == "codex":
        base.append(_effective_codex_approval_mode(record))
    if record.engine == "claude":
        base.append(_effective_claude_permission_mode(record) or "default")
    return PermissionPolicy.command_pattern(
        base, record.cwd or "", namespace="sb.background_sessions"
    )


def _background_approval_payload(record: BackgroundSessionRecord) -> dict[str, Any]:
    return {
        "display": f"{record.engine} background session",
        "pattern": _approval_pattern(record),
        "reason": f"{record.engine} background session requires approval before write-capable execution.",  # noqa: E501
        "background_session_id": record.session_id,
        "goal": record.goal,
    }


class _HealthPolicyInterrupted(Exception):
    def __init__(self, record: BackgroundSessionRecord) -> None:
        super().__init__("Background session paused by health policy.")
        self.record = record


def _health_policy_pattern(record: BackgroundSessionRecord, fingerprint: str) -> str:
    return PermissionPolicy.command_pattern(
        ["background-session-health", record.session_id, fingerprint],
        record.cwd or "",
        namespace="sb.background_sessions.health",
    )


def _stop_session_process(record: BackgroundSessionRecord) -> None:
    if process_is_alive(record.process_id):
        with suppress(OSError):
            os.kill(int(record.process_id or 0), signal.SIGTERM)


def _health_policy_payload(
    record: BackgroundSessionRecord,
    *,
    evaluation: Any,
    trigger: str,
) -> dict[str, Any]:
    reason = "; ".join(str(row.get("detail") or row.get("label")) for row in evaluation.breaches)
    return {
        "display": f"Health policy for {record.title or record.session_id}",
        "pattern": _health_policy_pattern(record, evaluation.fingerprint),
        "reason": reason or "Agent health policy threshold was crossed.",
        "subject": "Agent health policy",
        "background_session_id": record.session_id,
        "goal": record.goal,
        "health_policy": evaluation.policy.model_dump(mode="json", exclude_none=True),
        "health_policy_action": evaluation.policy.action,
        "health_policy_trigger": trigger,
        "health_policy_fingerprint": evaluation.fingerprint,
        "risk_flags": evaluation.breaches,
        "budget": evaluation.budget,
        "score": evaluation.score,
    }


def _metadata_without_pending_health_gate(
    record: BackgroundSessionRecord,
    *,
    request_id: str,
    status: str,
    fingerprint: str,
) -> dict[str, Any]:
    prior = record.metadata.get(ENFORCEMENT_METADATA_KEY)
    prior_payload = prior if isinstance(prior, dict) else {}
    return {
        **record.metadata,
        ENFORCEMENT_METADATA_KEY: {
            **prior_payload,
            "status": status,
            "request_id": None,
            "last_request_id": request_id,
            "approved_fingerprint": fingerprint if status == "approved" else "",
            "approved_at": _utc_now() if status == "approved" else prior_payload.get("approved_at"),
            "denied_at": _utc_now() if status == "denied" else prior_payload.get("denied_at"),
        },
    }


def _resolve_health_policy_gate(
    *,
    services: ServeServices,
    bg_store: BackgroundSessionStore,
    session_store: SessionStore,
    record: BackgroundSessionRecord,
) -> BackgroundSessionRecord:
    enforcement = record.metadata.get(ENFORCEMENT_METADATA_KEY)
    if not isinstance(enforcement, dict):
        return record
    request_id = str(enforcement.get("request_id") or "")
    if not request_id or not health_policy_is_approval_request(record, request_id):
        return record
    request = services.approval_policy.get_request(request_id)
    request_status = str((request or {}).get("status") or "")
    fingerprint = str(enforcement.get("fingerprint") or "")
    if request_status == "approved":
        updated = bg_store.update(
            record.session_id,
            status="queued" if record.status == "awaiting_approval" else record.status,
            approval_request_id=None,
            metadata=_metadata_without_pending_health_gate(
                record,
                request_id=request_id,
                status="approved",
                fingerprint=fingerprint,
            ),
        )
        session_store.append_event(
            record.session_id,
            "policy_decision",
            {
                "subject": "health_policy",
                "outcome": "approved",
                "reason": "Operator approved continuing after a health policy escalation.",
                "source": "background_health_policy",
                "request_id": request_id,
                "policy": record.metadata.get(POLICY_METADATA_KEY),
            },
        )
        _emit_state(session_store, updated)
        return updated
    if request_status == "denied":
        updated = bg_store.update(
            record.session_id,
            status="paused",
            process_id=None,
            approval_request_id=None,
            metadata=_metadata_without_pending_health_gate(
                record,
                request_id=request_id,
                status="denied",
                fingerprint=fingerprint,
            ),
        )
        session_store.append_event(
            record.session_id,
            "policy_decision",
            {
                "subject": "health_policy",
                "outcome": "denied",
                "reason": "Operator denied continuing after a health policy escalation.",
                "source": "background_health_policy",
                "request_id": request_id,
                "policy": record.metadata.get(POLICY_METADATA_KEY),
            },
        )
        _emit_state(session_store, updated)
        _emit_checkpoint(
            session_store=session_store,
            bg_store=bg_store,
            session_id=record.session_id,
            checkpoint_type="health_policy",
            status=updated.status,
            summary_text="Health policy approval was denied; session paused.",
            context={"request_id": request_id, "fingerprint": fingerprint},
            resume_cursor=request_id,
        )
        return updated
    return record


def _apply_health_policy_pause(
    *,
    bg_store: BackgroundSessionStore,
    session_store: SessionStore,
    record: BackgroundSessionRecord,
    evaluation: Any,
    trigger: str,
    kill_process: bool,
) -> BackgroundSessionRecord:
    if kill_process:
        _stop_session_process(record)
    metadata = {
        **record.metadata,
        ENFORCEMENT_METADATA_KEY: {
            "status": "paused",
            "action": "pause",
            "trigger": trigger,
            "fingerprint": evaluation.fingerprint,
            "breaches": evaluation.breaches,
            "budget": evaluation.budget,
            "enforced_at": _utc_now(),
        },
    }
    updated = bg_store.update(
        record.session_id,
        status="paused",
        process_id=None,
        metadata=metadata,
    )
    reason = "; ".join(str(row.get("detail") or row.get("label")) for row in evaluation.breaches)
    session_store.append_event(
        record.session_id,
        "policy_decision",
        {
            "subject": "health_policy",
            "outcome": "paused",
            "reason": reason,
            "source": "background_health_policy",
            "policy": evaluation.policy.model_dump(mode="json", exclude_none=True),
            "evidence": evaluation.breaches,
            "changed": "Background session status changed to paused.",
        },
    )
    _emit_state(session_store, updated)
    _emit_checkpoint(
        session_store=session_store,
        bg_store=bg_store,
        session_id=record.session_id,
        checkpoint_type="health_policy",
        status=updated.status,
        summary_text=reason or "Health policy paused the session.",
        context={
            "action": "pause",
            "trigger": trigger,
            "fingerprint": evaluation.fingerprint,
            "breaches": evaluation.breaches,
            "budget": evaluation.budget,
        },
        resume_cursor=f"health:{record.session_id}:{evaluation.fingerprint}",
    )
    return updated


def enforce_background_session_health_policy(
    *,
    services: ServeServices,
    bg_store: BackgroundSessionStore,
    session_store: SessionStore,
    record: BackgroundSessionRecord,
    trigger: str,
    kill_process: bool = False,
) -> BackgroundSessionRecord:
    record = _resolve_health_policy_gate(
        services=services,
        bg_store=bg_store,
        session_store=session_store,
        record=record,
    )
    if record.status not in {"running", "recovering"}:
        return record
    evaluation = evaluate_health_policy(
        record=record,
        bg_store=bg_store,
        session_store=session_store,
        observation_store=services.observation_store,
    )
    if not evaluation.should_enforce:
        return record

    enforcement = record.metadata.get(ENFORCEMENT_METADATA_KEY)
    if isinstance(enforcement, dict):
        request_id = str(enforcement.get("request_id") or "")
        if request_id and str(enforcement.get("fingerprint") or "") == evaluation.fingerprint:
            request = services.approval_policy.get_request(request_id)
            if request is not None and str(request.get("status") or "") == "pending":
                return bg_store.update(
                    record.session_id,
                    status="awaiting_approval",
                    approval_request_id=request_id,
                    process_id=None,
                )

    if evaluation.policy.action == "pause":
        return _apply_health_policy_pause(
            bg_store=bg_store,
            session_store=session_store,
            record=record,
            evaluation=evaluation,
            trigger=trigger,
            kill_process=kill_process,
        )

    if kill_process:
        _stop_session_process(record)
    request_payload = _health_policy_payload(record, evaluation=evaluation, trigger=trigger)
    request_id = services.approval_policy.create_approval_request(
        session_id=record.session_id,
        agent_id="background_session",
        tool_name="health_policy",
        person_id="local_operator",
        payload=request_payload,
    )
    metadata = {
        **record.metadata,
        ENFORCEMENT_METADATA_KEY: {
            "status": "pending_approval",
            "action": "approval",
            "trigger": trigger,
            "request_id": request_id,
            "fingerprint": evaluation.fingerprint,
            "breaches": evaluation.breaches,
            "budget": evaluation.budget,
            "enforced_at": _utc_now(),
        },
    }
    updated = bg_store.update(
        record.session_id,
        status="awaiting_approval",
        approval_request_id=request_id,
        process_id=None,
        metadata=metadata,
    )
    session_store.append_event(
        record.session_id,
        "approval_required",
        {
            "request_id": request_id,
            "reason": request_payload["reason"],
            "tool_name": "health_policy",
        },
    )
    session_store.append_event(
        record.session_id,
        "policy_decision",
        {
            "subject": "health_policy",
            "outcome": "approval_required",
            "reason": request_payload["reason"],
            "source": "background_health_policy",
            "request_id": request_id,
            "policy": request_payload["health_policy"],
            "evidence": evaluation.breaches,
            "changed": "Background session paused awaiting operator approval.",
        },
    )
    _emit_state(session_store, updated)
    _emit_checkpoint(
        session_store=session_store,
        bg_store=bg_store,
        session_id=record.session_id,
        checkpoint_type="health_policy",
        status=updated.status,
        summary_text=request_payload["reason"],
        context={
            "action": "approval",
            "trigger": trigger,
            "request_id": request_id,
            "fingerprint": evaluation.fingerprint,
            "breaches": evaluation.breaches,
            "budget": evaluation.budget,
        },
        resume_cursor=request_id,
    )
    return updated


def _resume_context_text(record: BackgroundSessionRecord) -> str:
    payload = record.metadata.get("resume_context")
    if isinstance(payload, dict):
        summary = str(payload.get("summary_text") or "").strip()
        if summary:
            return summary
    return ""


class _Heartbeat:
    def __init__(self, store: BackgroundSessionStore, session_id: str, *, interval_s: float = 5.0):
        self.store = store
        self.session_id = session_id
        self.interval_s = interval_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self, process_id: int) -> None:
        if self._thread is not None:
            return

        def _loop() -> None:
            while not self._stop.wait(self.interval_s):
                with suppress(Exception):
                    self.store.touch_heartbeat(self.session_id, process_id=process_id)

        self.store.touch_heartbeat(self.session_id, process_id=process_id)
        self._thread = threading.Thread(
            target=_loop, daemon=True, name=f"bg-heartbeat-{self.session_id}"
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None


def _emit_checkpoint(
    *,
    session_store: SessionStore,
    bg_store: BackgroundSessionStore,
    session_id: str,
    checkpoint_type: str,
    status: str,
    summary_text: str,
    context: dict[str, Any] | None = None,
    engine_payload: dict[str, Any] | None = None,
    resume_cursor: str | None = None,
) -> BackgroundSessionCheckpoint:
    checkpoint = bg_store.add_checkpoint(
        BackgroundSessionCheckpoint(
            session_id=session_id,
            sequence=bg_store.next_checkpoint_sequence(session_id),
            checkpoint_type=checkpoint_type,
            status=status,
            summary_text=_truncate(summary_text, 2000),
            context=context or {},
            engine_payload=engine_payload or {},
            resume_cursor=resume_cursor,
        )
    )
    session_store.append_event(
        session_id,
        "session_checkpoint",
        {
            "session_id": session_id,
            "sequence": checkpoint.sequence,
            "checkpoint_type": checkpoint.checkpoint_type,
            "status": checkpoint.status,
            "summary_text": checkpoint.summary_text,
            "resume_cursor": checkpoint.resume_cursor,
        },
    )
    record_background_session_checkpoint_trace(
        bg_store=bg_store,
        session_id=session_id,
        checkpoint=checkpoint,
    )
    return checkpoint


def _emit_state(session_store: SessionStore, record: BackgroundSessionRecord) -> None:
    session_store.append_event(record.session_id, "session_state", _session_state_payload(record))


def _record_artifact(
    *,
    bg_store: BackgroundSessionStore,
    record: BackgroundSessionRecord,
    artifact_type: str,
    uri: str,
    title: str = "",
    media_type: str = "",
    role: str = "",
    metadata: dict[str, Any] | None = None,
) -> BackgroundSessionArtifact | None:
    try:
        return bg_store.add_artifact(
            BackgroundSessionArtifact(
                session_id=record.session_id,
                artifact_type=artifact_type,
                title=title or artifact_type,
                uri=uri,
                media_type=media_type,
                role=role,
                metadata=metadata or {},
            )
        )
    except Exception:
        return None


def _record_final_output_artifact(
    *,
    bg_store: BackgroundSessionStore,
    record: BackgroundSessionRecord,
    text: str,
) -> None:
    _record_artifact(
        bg_store=bg_store,
        record=record,
        artifact_type="final_output",
        uri=f"session:{record.session_id}:final",
        title="Final output",
        media_type="text/plain",
        role="final",
        metadata={
            "status": record.status,
            "chars": len(text or ""),
        },
    )


def _expire_session(
    *,
    session_store: SessionStore,
    bg_store: BackgroundSessionStore,
    record: BackgroundSessionRecord,
) -> BackgroundSessionRecord:
    message = f"Background session expired at {record.expires_at}."
    updated = bg_store.update(
        record.session_id,
        status="failed",
        process_id=None,
        approval_request_id=None,
        ended_at=_utc_now(),
        last_error=message,
        metadata={**record.metadata, "last_error_code": "expired"},
    )
    session_store.append_event(
        record.session_id,
        "error",
        {"message": message, "error_code": "expired"},
    )
    _emit_state(session_store, updated)
    _emit_checkpoint(
        session_store=session_store,
        bg_store=bg_store,
        session_id=record.session_id,
        checkpoint_type="expired",
        status=updated.status,
        summary_text=message,
        context={"expires_at": record.expires_at},
    )
    return updated


def _retryable_exception(exc: Exception) -> bool:
    message = str(exc).strip().lower()
    return "approval was denied" not in message


def _fail_or_retry(
    *,
    session_store: SessionStore,
    bg_store: BackgroundSessionStore,
    record: BackgroundSessionRecord,
    message: str,
    checkpoint_type: str = "failed",
    engine_payload: dict[str, Any] | None = None,
    retryable: bool = True,
    error_code: str | None = None,
) -> BackgroundSessionRecord:
    summary = _truncate(message or "Background session failed.", 2000)
    metadata = {
        **record.metadata,
        **({"last_error_code": error_code} if error_code else {}),
    }
    can_retry = retryable and not _is_expired(record) and record.attempt_count <= record.max_retries
    if can_retry:
        updated = bg_store.update(
            record.session_id,
            status="recovering",
            process_id=None,
            approval_request_id=None,
            ended_at=None,
            last_error=summary,
            metadata={
                **metadata,
                "last_retry_at": _utc_now(),
                "last_retry_reason": summary,
            },
        )
        session_store.append_event(
            record.session_id,
            "error",
            {
                "message": summary,
                "retry_scheduled": True,
                "attempt_count": record.attempt_count,
                "max_retries": record.max_retries,
                **({"error_code": error_code} if error_code else {}),
            },
        )
        _emit_state(session_store, updated)
        _emit_checkpoint(
            session_store=session_store,
            bg_store=bg_store,
            session_id=record.session_id,
            checkpoint_type="retry_scheduled",
            status=updated.status,
            summary_text=(
                f"Attempt {record.attempt_count} failed; retry "
                f"{record.attempt_count} of {record.max_retries} scheduled."
            ),
            context={
                "attempt_count": record.attempt_count,
                "max_retries": record.max_retries,
                "last_error": summary,
            },
            engine_payload=engine_payload or {},
            resume_cursor=f"retry:{record.session_id}:{record.attempt_count}",
        )
        return updated

    updated = bg_store.update(
        record.session_id,
        status="failed",
        process_id=None,
        approval_request_id=None,
        ended_at=_utc_now(),
        last_error=summary,
        metadata=metadata,
    )
    session_store.append_event(
        record.session_id,
        "error",
        {
            "message": summary,
            **({"error_code": error_code} if error_code else {}),
        },
    )
    _emit_state(session_store, updated)
    _emit_checkpoint(
        session_store=session_store,
        bg_store=bg_store,
        session_id=record.session_id,
        checkpoint_type=checkpoint_type,
        status=updated.status,
        summary_text=summary,
        engine_payload=engine_payload or {},
    )
    return updated


def _ensure_chat_session(
    *,
    services: ServeServices,
    record: BackgroundSessionRecord,
) -> None:
    provider = record.provider or record.engine
    SessionStore(services.event_log).upsert_metadata(
        record.session_id,
        provider=provider,
        model=record.model,
        web_mode=record.web_mode,
        title=record.title or record.goal[:80],
    )


def _ensure_workspace(
    *,
    services: ServeServices,
    bg_store: BackgroundSessionStore,
    record: BackgroundSessionRecord,
) -> BackgroundSessionRecord:
    if is_sleep_time_session(record):
        return record
    if record.workspace_id or not _write_capable(record):
        return record
    planner = TaskPlanner(services.settings.paths.db_path)
    graph = planner.plan(record.goal)
    workspace = TaskWorkspaceManager(
        repo_root=Path(record.cwd or Path.cwd()),
        db_path=services.settings.paths.db_path,
        event_log=services.event_log,
    ).prepare(
        task_graph_id=graph.task_graph_id,
        permission_mode=record.permission_mode or "ask",
        sandbox_mode="workspace-write",
    )
    record = bg_store.update(
        record.session_id,
        task_graph_id=graph.task_graph_id,
        workspace_id=workspace.workspace_id,
        metadata={**record.metadata, "workspace_path": str(workspace.workspace_path)},
    )
    _record_artifact(
        bg_store=bg_store,
        record=record,
        artifact_type="task_graph",
        uri=f"task_graph:{graph.task_graph_id}",
        title=f"Task graph {graph.task_graph_id}",
        media_type="application/vnd.secondbrain.task-graph+json",
        role="plan",
        metadata={
            "task_graph_id": graph.task_graph_id,
            "risk_level": graph.risk_level,
            "status": graph.status,
            "step_count": len(graph.steps),
        },
    )
    _record_artifact(
        bg_store=bg_store,
        record=record,
        artifact_type="workspace",
        uri=f"file://{workspace.workspace_path}",
        title=f"Workspace {workspace.workspace_id}",
        media_type="inode/directory",
        role="workspace",
        metadata={
            "workspace_id": workspace.workspace_id,
            "task_graph_id": graph.task_graph_id,
            "workspace_path": str(workspace.workspace_path),
            "branch": workspace.branch,
            "dry_run": workspace.dry_run,
            "sandbox_mode": workspace.sandbox_mode,
            "workspace_reason": workspace.metadata.get("workspace_reason", ""),
        },
    )
    return record


def _bridge_error_code(result_text: str) -> str | None:
    normalized = result_text.strip().lower()
    if "not logged in" in normalized or "/login" in normalized:
        return "auth_required"
    if "credit balance is too low" in normalized:
        return "low_credit"
    if "timed out" in normalized:
        return "timeout"
    return None


def _bridge_adapter(record: BackgroundSessionRecord) -> ExternalBridgeAdapter:
    return get_engine_registry().build(record.engine)


def _requires_bridge_approval(
    services: ServeServices, record: BackgroundSessionRecord
) -> tuple[bool, str | None]:
    if not _write_capable(record):
        return False, None
    request_id = record.approval_request_id
    if request_id:
        request = services.approval_policy.get_request(request_id)
        if request is None:
            return True, None
        if str(request.get("status") or "") == "approved":
            return False, request_id
        if str(request.get("status") or "") == "denied":
            raise RuntimeError("Background session approval was denied.")
        return True, request_id
    return True, None


def spawn_session_worker(
    session_id: str,
    *,
    cwd: str | None = None,
    traceparent: str | None = None,
) -> subprocess.Popen[str]:
    cmd = [sys.executable, "-m", "brain.background_sessions.worker", session_id]
    env = {**os.environ}
    tp = traceparent or traceparent_for_session(session_id)
    env["TRACEPARENT"] = child_traceparent(tp)
    return subprocess.Popen(
        cmd,
        cwd=cwd or str(Path.cwd()),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
        start_new_session=True,
        env=env,
    )


def start_background_session(
    *,
    services: ServeServices,
    request: BackgroundSessionStartRequest,
    schedule: bool,
) -> BackgroundSessionRecord:
    bg_store = BackgroundSessionStore(services.settings.paths.db_path)
    metadata = dict(request.metadata)
    metadata[POLICY_METADATA_KEY] = policy_metadata(
        request.health_policy or metadata.get(POLICY_METADATA_KEY)
    )
    if request.context_topic:
        metadata["context_topic"] = request.context_topic
    if request.no_context:
        metadata["no_context"] = True
    if request.tool_sets:
        metadata["tool_sets"] = list(request.tool_sets)
    if "traceparent" not in metadata:
        metadata["traceparent"] = traceparent_for_session(request.session_id)
    parent_session_id = (
        request.parent_session_id
        or str(metadata.get("resume_source_session_id") or "").strip()
        or None
    )
    branch_source_event_id = request.branch_source_event_id or _coerce_int(
        metadata.get("resume_source_event_id")
    )
    branch_resume_cursor = (
        request.branch_resume_cursor or str(metadata.get("resume_cursor") or "").strip() or None
    )
    record = BackgroundSessionRecord(
        session_id=request.session_id,
        engine=request.engine,
        runner_kind=request.runner_kind,
        status="queued",
        title=request.title or request.goal[:80],
        goal=request.goal,
        cwd=str(Path(request.cwd).resolve()) if request.cwd else None,
        provider=request.provider if request.engine == "native" else request.engine,
        model=str(request.model or ""),
        web_mode=request.web_mode,
        top_k=request.top_k,
        agent_profile=str(request.agent_profile or ""),
        permission_mode=str(request.permission_mode or ""),
        approval_mode=str(request.approval_mode or ""),
        think_level=str(request.think_level or ""),
        attempt_count=0,
        max_retries=request.max_retries,
        expires_at=request.expires_at,
        parent_session_id=parent_session_id,
        branch_source_event_id=branch_source_event_id,
        branch_resume_cursor=branch_resume_cursor,
        metadata=metadata,
    )
    existing = bg_store.get(record.session_id)
    if existing is None:
        record = bg_store.create(record)
    else:
        record = bg_store.update(
            record.session_id,
            engine=record.engine,
            runner_kind=record.runner_kind,
            status="queued",
            title=record.title,
            goal=record.goal,
            cwd=record.cwd,
            provider=record.provider,
            model=record.model,
            web_mode=record.web_mode,
            top_k=record.top_k,
            agent_profile=record.agent_profile,
            permission_mode=record.permission_mode,
            approval_mode=record.approval_mode,
            think_level=record.think_level,
            attempt_count=0,
            max_retries=record.max_retries,
            expires_at=record.expires_at,
            parent_session_id=record.parent_session_id,
            branch_source_event_id=record.branch_source_event_id,
            branch_resume_cursor=record.branch_resume_cursor,
            process_id=None,
            approval_request_id=None,
            last_error="",
            last_output="",
            ended_at=None,
            metadata=record.metadata,
        )
    _ensure_chat_session(services=services, record=record)
    session_store = SessionStore(services.event_log)
    _emit_state(session_store, record)
    _emit_checkpoint(
        session_store=session_store,
        bg_store=bg_store,
        session_id=record.session_id,
        checkpoint_type="queued",
        status=record.status,
        summary_text=f"Queued {record.engine} background session.",
        engine_payload={"runner_kind": record.runner_kind},
    )
    if schedule:
        proc = spawn_session_worker(
            record.session_id,
            cwd=record.cwd,
            traceparent=str(record.metadata.get("traceparent") or ""),
        )
        record = bg_store.update(record.session_id, process_id=proc.pid)
        _emit_state(session_store, record)
    return record


def run_background_session_once(
    session_id: str,
    *,
    services: Any | None = None,
) -> BackgroundSessionRecord:
    if services is None:
        from brain.serve.services import build_services

        services = build_services(enforce_approvals=True)
    bg_store = BackgroundSessionStore(services.settings.paths.db_path)
    record = bg_store.get(session_id)
    if record is None:
        raise KeyError(f"Unknown background session: {session_id}")
    if record.status == "cancelled":
        return record

    session_store = SessionStore(services.event_log)
    _ensure_chat_session(services=services, record=record)
    if _is_expired(record):
        return _expire_session(session_store=session_store, bg_store=bg_store, record=record)
    record = _resolve_health_policy_gate(
        services=services,
        bg_store=bg_store,
        session_store=session_store,
        record=record,
    )
    if record.status in {"awaiting_approval", "paused"}:
        return record

    heartbeat = _Heartbeat(bg_store, session_id)
    process_id = os.getpid()
    record = bg_store.update(
        session_id,
        status="running",
        process_id=process_id,
        attempt_count=record.attempt_count + 1,
        started_at=record.started_at or _utc_now(),
        ended_at=None,
        last_error="",
    )
    heartbeat.start(process_id)
    _emit_state(session_store, record)
    _emit_checkpoint(
        session_store=session_store,
        bg_store=bg_store,
        session_id=session_id,
        checkpoint_type="start",
        status=record.status,
        summary_text=f"Started {record.engine} session.",
        engine_payload={"runner_kind": record.runner_kind},
    )
    record = enforce_background_session_health_policy(
        services=services,
        bg_store=bg_store,
        session_store=session_store,
        record=record,
        trigger="run_start",
        kill_process=False,
    )
    if record.status in {"awaiting_approval", "paused"}:
        return record
    session_store.append_event(
        session_id,
        "sandbox_notice",
        {
            "requested_backend": "background_session",
            "resolved_backend": ("task_workspace" if record.workspace_id else "best_effort_local"),
            "isolation": "workspace" if record.workspace_id else "best_effort",
            "reason": (
                "Background session is attached to a prepared task workspace."
                if record.workspace_id
                else "Background session is using local process execution without a hard sandbox."
            ),
        },
    )

    try:
        if _write_capable(record):
            record = _ensure_workspace(services=services, bg_store=bg_store, record=record)
            _emit_state(session_store, record)
            record = enforce_background_session_health_policy(
                services=services,
                bg_store=bg_store,
                session_store=session_store,
                record=record,
                trigger="workspace_prepared",
                kill_process=False,
            )
            if record.status in {"awaiting_approval", "paused"}:
                return record
            session_store.append_event(
                session_id,
                "sandbox_notice",
                {
                    "requested_backend": "background_session",
                    "resolved_backend": (
                        "task_workspace" if record.workspace_id else "best_effort_local"
                    ),
                    "isolation": "workspace" if record.workspace_id else "best_effort",
                    "reason": (
                        "Prepared a task workspace for write-capable background work."
                        if record.workspace_id
                        else "Write-capable background work is running without a dedicated hard sandbox."  # noqa: E501
                    ),
                },
            )

        if is_sleep_time_session(record):
            services.event_log.log_chat_message(record.session_id, "user", record.goal)
            result = run_sleep_time_pass(record=record, services=services)
            session_store.append_event(
                record.session_id,
                "sleep_time_reflection",
                {
                    "session_id": record.session_id,
                    "summary": result.reflection_summary,
                    "context": result.reflection_context,
                },
            )
            _emit_checkpoint(
                session_store=session_store,
                bg_store=bg_store,
                session_id=record.session_id,
                checkpoint_type="reflection",
                status="completed",
                summary_text=result.reflection_summary,
                context=result.reflection_context,
            )
            proposed = result.synthesis.get("proposed")
            candidate_count = len(proposed) if isinstance(proposed, list) else 0
            synthesis_summary = (
                f"Sleep-time consolidation identified {candidate_count} durable memory "
                f"candidate(s) across the recent episodic ledger."
            )
            session_store.append_event(
                record.session_id,
                "sleep_time_consolidation",
                {
                    "session_id": record.session_id,
                    "candidate_count": candidate_count,
                    "synthesis": result.synthesis,
                },
            )
            _emit_checkpoint(
                session_store=session_store,
                bg_store=bg_store,
                session_id=record.session_id,
                checkpoint_type="memory_consolidation",
                status="completed",
                summary_text=synthesis_summary,
                context={
                    "candidate_count": candidate_count,
                    "lookback_days": result.synthesis.get("lookback_days"),
                    "min_repeats": result.synthesis.get("min_repeats"),
                },
            )
            if result.proposal_id:
                review_store = MemoryReviewQueueStore(
                    services.settings.paths.db_path,
                    event_log=services.event_log,
                )
                proposal = review_store.get(result.proposal_id)
                item_count = len(proposal.items) if proposal is not None else 0
                session_store.append_event(
                    record.session_id,
                    "sleep_time_review_proposed",
                    {
                        "session_id": record.session_id,
                        "proposal_id": result.proposal_id,
                        "item_count": item_count,
                    },
                )
                _emit_checkpoint(
                    session_store=session_store,
                    bg_store=bg_store,
                    session_id=record.session_id,
                    checkpoint_type="review_proposed",
                    status="pending_review",
                    summary_text=result.proposal_summary,
                    engine_payload={
                        "proposal_id": result.proposal_id,
                        "item_count": item_count,
                    },
                    resume_cursor=result.proposal_id,
                )
            final_text = "\n".join(
                part
                for part in [
                    result.reflection_summary,
                    synthesis_summary,
                    result.proposal_summary,
                ]
                if part.strip()
            )
            services.event_log.log_chat_message(record.session_id, "assistant", final_text)
            record = bg_store.update(
                session_id,
                status="completed",
                process_id=None,
                approval_request_id=None,
                ended_at=_utc_now(),
                last_output=final_text,
                metadata={
                    **record.metadata,
                    "sleep_time": True,
                    "sleep_time_last_result": result.to_dict(),
                },
            )
            session_store.append_event(
                record.session_id,
                "completed",
                {
                    "session_id": record.session_id,
                    "text": final_text,
                    "usage_available": False,
                },
            )
            _record_final_output_artifact(bg_store=bg_store, record=record, text=final_text)
            _emit_state(session_store, record)
            _emit_checkpoint(
                session_store=session_store,
                bg_store=bg_store,
                session_id=record.session_id,
                checkpoint_type="completed",
                status=record.status,
                summary_text=_truncate(final_text),
                engine_payload={
                    "sleep_time": True,
                    "proposal_id": result.proposal_id,
                },
            )
            return record

        if record.engine == "native" and record.runner_kind == "chat":
            from brain.serve.chat_runtime import resume_chat_approval, send_chat
            from brain.serve.models import ChatApprovalResumeRequest, ChatSendRequest

            request = ChatSendRequest(
                message=record.goal,
                session_id=record.session_id,
                provider=record.provider or "openai",
                model=record.model or None,
                web_mode=record.web_mode,
                top_k=record.top_k,
                agent_profile=record.agent_profile or None,
                permission_mode=record.permission_mode or None,
                approval_mode=record.approval_mode or None,
                think_level=record.think_level or None,
                tool_sets=_coerce_string_list(record.metadata.get("tool_sets")),
                stream=False,
            )
            if record.approval_request_id:
                approval = services.approval_policy.get_request(record.approval_request_id)
                if approval is None:
                    raise RuntimeError("Approval request not found for background session.")
                if str(approval.get("status") or "") != "approved":
                    record = bg_store.update(
                        session_id,
                        status="awaiting_approval",
                        process_id=None,
                    )
                    _emit_state(session_store, record)
                    return record
                payload = asyncio.run(
                    resume_chat_approval(
                        services,
                        record.approval_request_id,
                        ChatApprovalResumeRequest(stream=False),
                    )
                )
            else:
                payload = asyncio.run(send_chat(services, request))
            approval_request_id = str(payload.get("approval_request_id") or "") or None
            if approval_request_id and not payload.get("resumed"):
                session_store.append_event(
                    session_id,
                    "policy_decision",
                    {
                        "subject": "background_session",
                        "outcome": "approval_required",
                        "reason": "Native background chat requires approval before the write-capable action can continue.",  # noqa: E501
                        "source": "background_native_chat",
                        "request_id": approval_request_id,
                    },
                )
                record = bg_store.update(
                    session_id,
                    status="awaiting_approval",
                    approval_request_id=approval_request_id,
                    process_id=None,
                    last_output=str(payload.get("message") or ""),
                )
                _emit_state(session_store, record)
                _emit_checkpoint(
                    session_store=session_store,
                    bg_store=bg_store,
                    session_id=session_id,
                    checkpoint_type="approval",
                    status=record.status,
                    summary_text="Session is waiting for approval.",
                    engine_payload={"approval_request_id": approval_request_id},
                    resume_cursor=approval_request_id,
                )
                return record
            record = bg_store.update(
                session_id,
                status="completed",
                approval_request_id=None,
                process_id=None,
                ended_at=_utc_now(),
                last_output=str(payload.get("message") or ""),
            )
            _record_final_output_artifact(
                bg_store=bg_store,
                record=record,
                text=str(payload.get("message") or ""),
            )
            _emit_state(session_store, record)
            _emit_checkpoint(
                session_store=session_store,
                bg_store=bg_store,
                session_id=session_id,
                checkpoint_type="completed",
                status=record.status,
                summary_text=_truncate(str(payload.get("message") or "Completed native session.")),
            )
            return record

        if record.engine == "native" and record.runner_kind == "agentic":
            services.event_log.log_chat_message(record.session_id, "user", record.goal)
            resume_context = _resume_context_text(record)

            class _Callbacks:
                def on_step_progress(
                    self, step_id: str, description: str, status: str, wave_idx: int
                ) -> None:
                    nonlocal record
                    session_store.append_event(
                        record.session_id,
                        "step_progress",
                        {
                            "session_id": record.session_id,
                            "step_id": step_id,
                            "description": description,
                            "status": status,
                            "wave": wave_idx,
                        },
                    )
                    session_store.append_event(
                        record.session_id,
                        "thinking",
                        {
                            "text": f"[wave {wave_idx}] {step_id} {status}: {description}",
                        },
                    )
                    _emit_checkpoint(
                        session_store=session_store,
                        bg_store=bg_store,
                        session_id=record.session_id,
                        checkpoint_type="step",
                        status=status,
                        summary_text=f"{step_id} {status}: {description}",
                        engine_payload={"wave_idx": wave_idx, "step_id": step_id},
                    )
                    record = enforce_background_session_health_policy(
                        services=services,
                        bg_store=bg_store,
                        session_store=session_store,
                        record=record,
                        trigger="step_progress",
                        kill_process=False,
                    )
                    if record.status in {"awaiting_approval", "paused"}:
                        raise _HealthPolicyInterrupted(record)

            commit_gate = None
            commit_gate_root = record.cwd
            if bool(record.metadata.get("commit_gate", False)):
                from brain.agent.project_mode.commit_gate import SessionCommitGate

                commit_gate = SessionCommitGate()

            runtime = AgenticRuntime(
                event_log=services.event_log,
                callbacks=_Callbacks(),
                commit_gate=commit_gate,
                commit_gate_root=commit_gate_root,
            )
            ctx = RunContext.create(
                agent_name="agentic",
                intent=(
                    f"{record.goal}\n\n[Resume context]\n{resume_context}"
                    if resume_context
                    else record.goal
                ),
                session_id=record.session_id,
                metadata={"source": "background_session"},
            )
            run_goal = (
                f"{record.goal}\n\n[Resume context]\n{resume_context}"
                if resume_context
                else record.goal
            )
            run_record = runtime.run(run_goal, ctx)
            final_text = run_record.final_answer or f"Agentic run {run_record.run_id} completed."
            services.event_log.log_chat_message(record.session_id, "assistant", final_text)
            record = bg_store.update(
                session_id,
                status="completed",
                process_id=None,
                ended_at=_utc_now(),
                last_output=final_text,
                metadata={**record.metadata, "run_id": run_record.run_id},
            )
            _record_artifact(
                bg_store=bg_store,
                record=record,
                artifact_type="agentic_run",
                uri=f"agentic:{run_record.run_id}",
                title=f"Agentic run {run_record.run_id}",
                media_type="application/vnd.secondbrain.agentic-run+json",
                role="run_record",
                metadata={
                    "run_id": run_record.run_id,
                    "session_id": record.session_id,
                },
            )
            _record_final_output_artifact(bg_store=bg_store, record=record, text=final_text)
            session_store.append_event(
                record.session_id,
                "completed",
                {
                    "session_id": record.session_id,
                    "text": final_text,
                    "run_id": run_record.run_id,
                    "usage_available": False,
                },
            )
            _emit_state(session_store, record)
            _emit_checkpoint(
                session_store=session_store,
                bg_store=bg_store,
                session_id=record.session_id,
                checkpoint_type="completed",
                status=record.status,
                summary_text=_truncate(final_text),
                engine_payload={"run_id": run_record.run_id},
            )
            return record

        adapter = _bridge_adapter(record)
        waiting_for_approval, request_id = _requires_bridge_approval(services, record)
        if waiting_for_approval:
            request_id = request_id or services.approval_policy.create_approval_request(
                session_id=record.session_id,
                agent_id="background_session",
                tool_name=f"{record.engine}_session",
                person_id="local_cli",
                payload=_background_approval_payload(record),
            )
            record = bg_store.update(
                session_id,
                status="awaiting_approval",
                approval_request_id=request_id,
                process_id=None,
            )
            session_store.append_event(
                session_id,
                "approval_required",
                {
                    "request_id": request_id,
                    "reason": f"{record.engine} session requires approval before write-capable execution.",  # noqa: E501
                    "tool_name": f"{record.engine}_session",
                },
            )
            session_store.append_event(
                session_id,
                "policy_decision",
                {
                    "subject": "background_session",
                    "outcome": "approval_required",
                    "reason": f"{record.engine} session requires approval before write-capable execution.",  # noqa: E501
                    "source": "background_bridge_policy",
                    "request_id": request_id,
                    "tool_name": f"{record.engine}_session",
                },
            )
            _emit_state(session_store, record)
            _emit_checkpoint(
                session_store=session_store,
                bg_store=bg_store,
                session_id=session_id,
                checkpoint_type="approval",
                status=record.status,
                summary_text=f"{record.engine} session is waiting for approval.",
                resume_cursor=request_id,
            )
            return record

        if record.approval_request_id:
            request = services.approval_policy.get_request(record.approval_request_id)
            if request is not None and str(request.get("status") or "") == "denied":
                raise RuntimeError("Background session approval was denied.")

        adapter.start_session(record)
        context_preamble, environment_payload = _bridge_context_for_record(record)
        services.event_log.log_chat_message(record.session_id, "user", record.goal)
        step = ExternalBridgeStep(
            task=record.goal,
            context_preamble=context_preamble,
            cwd=record.cwd,
            model=record.model or None,
        )
        result = (
            adapter.resume(record, step)
            if record.approval_request_id
            else adapter.run_step(record, step)
        )
        rendered = adapter.render_user_output(result)
        if result.ok:
            services.event_log.log_chat_message(record.session_id, "assistant", rendered)
            record = bg_store.update(
                session_id,
                status="completed",
                process_id=None,
                approval_request_id=None,
                ended_at=_utc_now(),
                last_output=rendered,
            )
            session_store.append_event(
                session_id,
                "completed",
                {
                    "session_id": session_id,
                    "text": rendered,
                    "usage_available": False,
                    "provider": record.engine,
                    "model": record.model,
                },
            )
            _record_final_output_artifact(bg_store=bg_store, record=record, text=rendered)
            _emit_state(session_store, record)
            _emit_checkpoint(
                session_store=session_store,
                bg_store=bg_store,
                session_id=session_id,
                checkpoint_type="completed",
                status=record.status,
                summary_text=_truncate(rendered),
                engine_payload=_bridge_engine_payload(adapter, record, result, environment_payload),
            )
            return record

        error_code = _bridge_error_code(rendered or result.stderr)
        services.event_log.log_chat_message(
            record.session_id,
            "assistant",
            rendered or result.stderr or f"{record.engine} failed",
            metadata={"background_error_code": error_code} if error_code else None,
        )
        return _fail_or_retry(
            session_store=session_store,
            bg_store=bg_store,
            record=record,
            message=result.stderr or rendered or f"{record.engine} session failed",
            checkpoint_type="failed",
            engine_payload=_bridge_engine_payload(adapter, record, result, environment_payload),
            retryable=error_code not in {"auth_required", "low_credit"},
            error_code=error_code,
        )
    except _HealthPolicyInterrupted as interrupted:
        return interrupted.record
    except Exception as exc:
        return _fail_or_retry(
            session_store=session_store,
            bg_store=bg_store,
            record=record,
            message=str(exc),
            checkpoint_type="failed",
            retryable=_retryable_exception(exc),
        )
    finally:
        heartbeat.stop()
        with suppress(Exception):
            bg_store.touch_heartbeat(session_id, process_id=None)


def pause_background_session(
    *,
    services: ServeServices,
    session_id: str,
) -> BackgroundSessionRecord:
    bg_store = BackgroundSessionStore(services.settings.paths.db_path)
    record = bg_store.pause(session_id)
    session_store = SessionStore(services.event_log)
    _emit_state(session_store, record)
    _emit_checkpoint(
        session_store=session_store,
        bg_store=bg_store,
        session_id=session_id,
        checkpoint_type="paused",
        status=record.status,
        summary_text="Background session paused.",
    )
    return record


def cancel_background_session(
    *,
    services: ServeServices,
    session_id: str,
) -> BackgroundSessionRecord:
    bg_store = BackgroundSessionStore(services.settings.paths.db_path)
    record = bg_store.cancel(session_id)
    session_store = SessionStore(services.event_log)
    _emit_state(session_store, record)
    _emit_checkpoint(
        session_store=session_store,
        bg_store=bg_store,
        session_id=session_id,
        checkpoint_type="cancelled",
        status=record.status,
        summary_text="Background session cancelled.",
    )
    return record


def expire_background_session(
    *,
    services: ServeServices,
    session_id: str,
    reason: str = "Expired by operator recovery action.",
) -> BackgroundSessionRecord:
    bg_store = BackgroundSessionStore(services.settings.paths.db_path)
    current = bg_store.get(session_id)
    if current is None:
        raise KeyError(f"Unknown background session: {session_id}")
    record = bg_store.update(
        session_id,
        status="failed",
        process_id=None,
        approval_request_id=None,
        ended_at=_utc_now(),
        last_error=reason,
        metadata={**current.metadata, "last_error_code": "operator_expired"},
    )
    session_store = SessionStore(services.event_log)
    session_store.append_event(
        session_id,
        "error",
        {"message": reason, "error_code": "operator_expired"},
    )
    _emit_state(session_store, record)
    _emit_checkpoint(
        session_store=session_store,
        bg_store=bg_store,
        session_id=session_id,
        checkpoint_type="expired",
        status=record.status,
        summary_text=reason,
        context={"operator_action": "expire"},
    )
    return record


class BackgroundSessionSupervisor:
    """Serve-owned supervisor for detached session recovery and API scheduling.

    Recovery loop uses exponential backoff + jitter so a flapping session
    doesn't cause a thundering-herd of rapid restart attempts.
    """

    def __init__(
        self,
        *,
        services: ServeServices,
        enabled: bool = True,
        interval_seconds: int = 10,
        max_concurrency: int = 2,
        backoff_base: float = 1.0,
        backoff_max: float = 60.0,
        jitter_factor: float = 0.25,
    ) -> None:
        self.services = services
        self.enabled = enabled
        self.interval_seconds = max(1, int(interval_seconds))
        self.max_concurrency = max(1, int(max_concurrency))
        self.backoff_base = max(0.1, float(backoff_base))
        self.backoff_max = max(self.backoff_base, float(backoff_max))
        self.jitter_factor = max(0.0, min(1.0, float(jitter_factor)))
        self._task: asyncio.Task[None] | None = None
        self._consecutive_empty_loops: int = 0

    async def start(self) -> None:
        if not self.enabled or self._task is not None:
            return
        await asyncio.to_thread(self.recover_once, trigger="startup")
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    def recover_once(self, *, trigger: str) -> list[str]:
        bg_store = BackgroundSessionStore(self.services.settings.paths.db_path)
        rows = bg_store.list(limit=200)
        session_store = SessionStore(self.services.event_log)
        live_running = sum(1 for row in rows if process_is_alive(row.process_id))
        started: list[str] = []
        for row in rows:
            row = _resolve_health_policy_gate(
                services=self.services,
                bg_store=bg_store,
                session_store=session_store,
                record=row,
            )
            if row.status in {"completed", "failed", "cancelled", "awaiting_approval", "paused"}:
                continue
            if _is_expired(row):
                _expire_session(session_store=session_store, bg_store=bg_store, record=row)
                continue
            row = enforce_background_session_health_policy(
                services=self.services,
                bg_store=bg_store,
                session_store=session_store,
                record=row,
                trigger=f"supervisor:{trigger}",
                kill_process=True,
            )
            if row.status in {"awaiting_approval", "paused"}:
                continue
            if process_is_alive(row.process_id):
                continue
            if live_running >= self.max_concurrency:
                break
            target_status = "recovering" if row.status == "running" else "queued"
            updated = bg_store.update(row.session_id, status=target_status, process_id=None)
            _emit_state(session_store, updated)
            proc = spawn_session_worker(
                updated.session_id,
                cwd=updated.cwd,
                traceparent=str(updated.metadata.get("traceparent") or ""),
            )
            bg_store.update(updated.session_id, process_id=proc.pid)
            started.append(updated.session_id)
            live_running += 1
        if started:
            self.services.event_log.log_event(
                event_type="background_sessions.recover",
                actor="system",
                session_id="serve:background_sessions",
                inputs={"trigger": trigger},
                outputs={"started": started},
                status="completed",
                metadata={"component": "background_session_supervisor"},
            )
        return started

    def start_session(self, request: BackgroundSessionStartRequest) -> BackgroundSessionRecord:
        return start_background_session(services=self.services, request=request, schedule=True)

    def resume_session(self, session_id: str) -> BackgroundSessionRecord:
        bg_store = BackgroundSessionStore(self.services.settings.paths.db_path)
        record = bg_store.get(session_id)
        if record is None:
            raise KeyError(f"Unknown background session: {session_id}")
        if record.status == "cancelled":
            raise RuntimeError("Cannot resume a cancelled background session.")
        if _is_expired(record):
            return _expire_session(
                session_store=SessionStore(self.services.event_log),
                bg_store=bg_store,
                record=record,
            )
        session_store = SessionStore(self.services.event_log)
        record = _resolve_health_policy_gate(
            services=self.services,
            bg_store=bg_store,
            session_store=session_store,
            record=record,
        )
        if record.status in {"awaiting_approval", "paused"}:
            return record
        if process_is_alive(record.process_id):
            return record
        updated = bg_store.update(
            session_id,
            status="queued" if record.status != "running" else "recovering",
            process_id=None,
        )
        proc = spawn_session_worker(
            session_id,
            cwd=updated.cwd,
            traceparent=str(updated.metadata.get("traceparent") or ""),
        )
        return bg_store.update(session_id, process_id=proc.pid)

    def pause_session(self, session_id: str) -> BackgroundSessionRecord:
        return pause_background_session(services=self.services, session_id=session_id)

    def cancel_session(self, session_id: str) -> BackgroundSessionRecord:
        return cancel_background_session(services=self.services, session_id=session_id)

    def _backoff_delay(self) -> float:
        """Exponential delay with jitter.

        When no sessions are active the supervisor backs off up to backoff_max
        so it doesn't busy-poll. When sessions are running it stays at the
        base interval for fast recovery.
        """
        import random

        exponent = min(self._consecutive_empty_loops, 6)
        base_delay = min(self.backoff_base * (2**exponent), self.backoff_max)
        jitter = base_delay * self.jitter_factor * (2 * random.random() - 1)
        return max(self.backoff_base, base_delay + jitter)

    async def _loop(self) -> None:
        while True:
            delay = self._backoff_delay()
            await asyncio.sleep(delay)
            try:
                started = await asyncio.to_thread(self.recover_once, trigger="loop")
                if started:
                    self._consecutive_empty_loops = 0
                else:
                    self._consecutive_empty_loops = min(self._consecutive_empty_loops + 1, 8)
            except Exception:
                self._consecutive_empty_loops = 0
                continue
