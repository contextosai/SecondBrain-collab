"""Background-session runtime event diagnostics."""

from __future__ import annotations

from brain.runtime.contracts import RuntimeEventRecord


def _runtime_event_subject(payload: dict[str, object]) -> str:
    for key in ("tool_name", "subject", "provider_actual", "provider_requested", "reason"):
        value = str(payload.get(key) or "").strip()
        if value:
            return value
    return ""


def normalize_runtime_events(
    *,
    session_id: str,
    events: list[dict[str, object]],
    checkpoints: list[dict[str, object]],
) -> list[dict[str, object]]:
    out: list[RuntimeEventRecord] = []
    for event in events:
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        payload_dict = dict(payload) if isinstance(payload, dict) else {}
        event_type = str(event.get("type") or "")
        status = str(payload_dict.get("status") or payload_dict.get("outcome") or "")
        source_event_id = event.get("event_id")
        out.append(
            RuntimeEventRecord(
                event_type=event_type,
                surface="session_event",
                session_id=session_id,
                turn_id=str(payload_dict.get("turn_id") or "") or None,
                trace_id=str(payload_dict.get("trace_id") or "") or None,
                status=status,
                subject=_runtime_event_subject(payload_dict),
                payload=payload_dict,
                timestamp=str(event.get("ts") or ""),
                source_event_id=(
                    int(source_event_id or 0) if str(source_event_id or "").isdigit() else None
                ),
            )
        )
    for checkpoint in checkpoints:
        out.append(
            RuntimeEventRecord(
                event_type="checkpoint",
                surface="background_session",
                session_id=session_id,
                status=str(checkpoint.get("status") or ""),
                subject=str(checkpoint.get("checkpoint_type") or "checkpoint"),
                payload=dict(checkpoint),
                timestamp=str(checkpoint.get("created_at") or ""),
                source_event_id=(
                    int(checkpoint.get("checkpoint_id"))
                    if checkpoint.get("checkpoint_id") is not None
                    else None
                ),
            )
        )
    return [
        row.to_dict()
        for row in sorted(out, key=lambda item: (item.timestamp or "", item.event_type))
    ]


def session_resume_hints(background: dict[str, object] | None) -> list[dict[str, str]]:
    if not background:
        return []
    status = str(background.get("status") or "")
    session_id = str(background.get("session_id") or "")
    hints: list[dict[str, str]] = []
    if status in {"queued", "paused", "recovering", "awaiting_approval", "failed"}:
        hints.append(
            {
                "action": "resume",
                "method": "POST",
                "path": f"/sessions/{session_id}/recover",
                "command": f"sb sessions recover {session_id} --action resume --json",
            }
        )
    if status in {"queued", "running", "paused", "recovering", "awaiting_approval"}:
        hints.append(
            {
                "action": "cancel",
                "method": "POST",
                "path": f"/sessions/{session_id}/recover",
                "command": f"sb sessions recover {session_id} --action cancel --json",
            }
        )
    return hints
