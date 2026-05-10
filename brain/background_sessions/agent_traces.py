"""Agent-harness trace receipts for durable background sessions."""

from __future__ import annotations

import re
from contextlib import suppress
from typing import Any

from brain.agent_harness import (
    AgentRunEngine,
    AgentRunStatus,
    AgentRunTrace,
    AgentRunTraceEvent,
    AgentRunTraceStore,
    AgentRunnerKind,
    Checkpoint,
    CheckpointStatus,
    CheckpointType,
    TaskRun,
)

from .models import (
    BackgroundSessionArtifact,
    BackgroundSessionCheckpoint,
    BackgroundSessionRecord,
)


def _clean_id(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.:-]+", "_", str(value or "").strip())
    return cleaned.strip("._:-") or "background_session"


def background_session_trace_id(session_id: str) -> str:
    """Return the stable agent-harness trace id for a background session."""

    return f"trace_bg_{_clean_id(session_id)}"


def _run_id(record: BackgroundSessionRecord) -> str:
    return f"run_bg_{_clean_id(record.session_id)}"


def _engine(value: str) -> AgentRunEngine:
    with suppress(ValueError):
        return AgentRunEngine(value)
    return AgentRunEngine.EXTERNAL


def _runner_kind(value: str) -> AgentRunnerKind:
    with suppress(ValueError):
        return AgentRunnerKind(value)
    return AgentRunnerKind.BRIDGE


def _status(value: str) -> AgentRunStatus:
    with suppress(ValueError):
        return AgentRunStatus(value)
    return AgentRunStatus.RUNNING


def _checkpoint_type(value: str) -> CheckpointType:
    normalized = str(value or "").strip().lower()
    if normalized in {"completed", "final"}:
        return CheckpointType.FINAL
    if normalized in {"approval", "approval_required"}:
        return CheckpointType.APPROVAL
    if normalized in {"retry_scheduled", "recovering", "recovery", "expired"}:
        return CheckpointType.RECOVERY
    if normalized in {"step", "tool"}:
        return CheckpointType.TOOL
    if normalized in {"continuity", "reflection", "memory_consolidation", "review_proposed"}:
        return CheckpointType.CONTINUITY
    return CheckpointType.STATE


def _checkpoint_status(value: str) -> CheckpointStatus:
    normalized = str(value or "").strip().lower()
    if normalized in {"failed", "cancelled"}:
        return CheckpointStatus.FAILED
    if normalized in {"queued", "running", "awaiting_approval", "paused", "recovering"}:
        return CheckpointStatus.PENDING
    return CheckpointStatus.READY


def _event_type_for_checkpoint(checkpoint_type: str) -> str:
    normalized = str(checkpoint_type or "").strip().lower()
    mapping = {
        "queued": "background_session.queued",
        "start": "background_session.started",
        "completed": "background_session.completed",
        "failed": "background_session.failed",
        "expired": "background_session.expired",
        "paused": "background_session.paused",
        "cancelled": "background_session.cancelled",
        "approval": "background_session.approval_required",
        "retry_scheduled": "background_session.retry_scheduled",
        "health_policy": "background_session.health_policy",
        "step": "background_session.step",
    }
    return mapping.get(normalized, "background_session.checkpoint")


def _artifact_refs(artifacts: list[BackgroundSessionArtifact]) -> list[str]:
    refs: list[str] = []
    for artifact in artifacts:
        ref = artifact.uri or artifact.artifact_id
        if ref:
            refs.append(str(ref))
    return list(dict.fromkeys(refs))


def task_run_from_background_session(
    record: BackgroundSessionRecord,
    *,
    artifacts: list[BackgroundSessionArtifact] | None = None,
) -> TaskRun:
    """Convert current background-session state into a portable TaskRun."""

    artifact_rows = list(artifacts or [])
    return TaskRun(
        run_id=_run_id(record),
        task_id=record.task_graph_id or record.session_id,
        session_id=record.session_id,
        parent_run_id=(
            f"run_bg_{_clean_id(record.parent_session_id)}" if record.parent_session_id else None
        ),
        trace_id=background_session_trace_id(record.session_id),
        engine=_engine(record.engine),
        runner_kind=_runner_kind(record.runner_kind),
        status=_status(record.status),
        title=record.title,
        goal=record.goal,
        cwd=record.cwd,
        provider=record.provider,
        model=record.model,
        agent_profile=record.agent_profile,
        artifact_refs=_artifact_refs(artifact_rows),
        created_at=record.created_at,
        updated_at=record.updated_at,
        started_at=record.started_at,
        ended_at=record.ended_at,
        error=record.last_error,
        metadata={
            "source": "background_session",
            "permission_mode": record.permission_mode,
            "approval_mode": record.approval_mode,
            "think_level": record.think_level,
            "task_graph_id": record.task_graph_id,
            "workspace_id": record.workspace_id,
            "approval_request_id": record.approval_request_id,
            "attempt_count": record.attempt_count,
            "max_retries": record.max_retries,
            "parent_session_id": record.parent_session_id,
            "branch_source_event_id": record.branch_source_event_id,
            "branch_resume_cursor": record.branch_resume_cursor,
            "traceparent": record.metadata.get("traceparent"),
        },
    )


def checkpoint_from_background_session(
    checkpoint: BackgroundSessionCheckpoint,
    *,
    run_id: str,
) -> Checkpoint:
    """Convert a background-session checkpoint row into the harness contract."""

    checkpoint_id = (
        f"bgcp_{checkpoint.checkpoint_id}"
        if checkpoint.checkpoint_id is not None
        else f"bgcp_{_clean_id(checkpoint.session_id)}_{checkpoint.sequence}"
    )
    return Checkpoint(
        checkpoint_id=checkpoint_id,
        run_id=run_id,
        session_id=checkpoint.session_id,
        sequence=checkpoint.sequence,
        checkpoint_type=_checkpoint_type(checkpoint.checkpoint_type),
        status=_checkpoint_status(checkpoint.status),
        summary=checkpoint.summary_text,
        state={
            "status": checkpoint.status,
            "context": checkpoint.context,
            "engine_payload": checkpoint.engine_payload,
        },
        resume_cursor=checkpoint.resume_cursor,
        created_at=checkpoint.created_at,
        metadata={
            "source": "background_session",
            "background_checkpoint_id": checkpoint.checkpoint_id,
            "background_checkpoint_type": checkpoint.checkpoint_type,
        },
    )


def record_background_session_checkpoint_trace(
    *,
    bg_store: Any,
    session_id: str,
    checkpoint: BackgroundSessionCheckpoint,
    event_type: str | None = None,
) -> None:
    """Best-effort append of a background-session checkpoint to AgentRunTrace."""

    with suppress(Exception):
        record = bg_store.get(session_id)
        if record is None:
            return
        artifacts = bg_store.list_artifacts(session_id, limit=500)
        task_run = task_run_from_background_session(record, artifacts=artifacts)
        harness_checkpoint = checkpoint_from_background_session(
            checkpoint,
            run_id=task_run.run_id,
        )
        event = AgentRunTraceEvent(
            event_type=event_type or _event_type_for_checkpoint(checkpoint.checkpoint_type),
            run_id=task_run.run_id,
            session_id=record.session_id,
            checkpoint_id=harness_checkpoint.checkpoint_id,
            status=record.status,
            summary=checkpoint.summary_text,
            payload={
                "session": {
                    "session_id": record.session_id,
                    "engine": record.engine,
                    "runner_kind": record.runner_kind,
                    "status": record.status,
                    "attempt_count": record.attempt_count,
                    "approval_request_id": record.approval_request_id,
                    "workspace_id": record.workspace_id,
                    "task_graph_id": record.task_graph_id,
                },
                "checkpoint": checkpoint.model_dump(mode="json"),
            },
        )
        trace_store = AgentRunTraceStore()
        trace_id = background_session_trace_id(record.session_id)
        try:
            trace = trace_store.get(trace_id)
        except FileNotFoundError:
            trace = AgentRunTrace(
                trace_id=trace_id,
                run_id=task_run.run_id,
                session_id=record.session_id,
                task_run=task_run,
                checkpoints=[harness_checkpoint],
                events=[event],
                metadata={"source": "background_session"},
            )
            trace_store.put(trace)
            return

        trace.run_id = task_run.run_id
        trace.session_id = record.session_id
        trace.task_run = task_run
        checkpoint_by_id = {row.checkpoint_id: row for row in trace.checkpoints}
        checkpoint_by_id[harness_checkpoint.checkpoint_id] = harness_checkpoint
        trace.checkpoints = sorted(
            checkpoint_by_id.values(),
            key=lambda row: (row.sequence, row.created_at, row.checkpoint_id),
        )
        trace.events.append(event)
        trace.metadata = {**trace.metadata, "source": "background_session"}
        trace_store.put(trace)
