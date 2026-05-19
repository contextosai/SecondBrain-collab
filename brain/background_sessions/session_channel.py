"""Deterministic channel projections for durable background sessions."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any, Iterable, Literal

from brain.background_sessions.models import BackgroundSessionRecord
from brain.chat.session_store import SessionEvent

ParticipantKind = Literal["agent", "human", "runtime", "tool"]

RUNTIME_PARTICIPANT_ID = "runtime:secondbrain"
LOCAL_OPERATOR_PARTICIPANT_ID = "human:local_operator"


@dataclass(frozen=True, slots=True)
class SessionChannelParticipant:
    """A stable actor identity within one durable session channel."""

    participant_id: str
    kind: ParticipantKind
    label: str
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class SessionChannelEnvelope:
    """A stamped event-log row projected as a channel message envelope."""

    envelope_id: str
    event_id: int
    session_id: str
    ts: str
    event_type: str
    sender_id: str
    recipient_ids: list[str]
    summary: str
    payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class _ProjectionEvent:
    event_id: int
    session_id: str
    ts: str
    type: str
    payload: dict[str, Any]


def background_session_channel_projection(
    record: BackgroundSessionRecord,
    events: Iterable[SessionEvent | dict[str, Any]],
    *,
    limit: int = 120,
) -> dict[str, Any]:
    """Project raw session events into a bounded participant/channel view.

    The event log remains authoritative. This projection is intentionally
    deterministic and side-effect free so clients can render the current channel
    state without smuggling routing or HITL semantics into model prompts.
    """

    ordered_events = [
        _coerce_event(record, event, fallback_event_id=idx)
        for idx, event in enumerate(events, start=1)
    ]
    visible_events = ordered_events[-max(1, int(limit)) :]
    participants = _base_participants(record)
    envelopes: list[SessionChannelEnvelope] = []

    for event in visible_events:
        envelope = _event_envelope(record, event)
        envelopes.append(envelope)
        _ensure_participant(participants, record, envelope.sender_id, event)
        for recipient_id in envelope.recipient_ids:
            _ensure_participant(participants, record, recipient_id, event)

    last_event_id = envelopes[-1].event_id if envelopes else None
    return {
        "channel_id": f"session:{record.session_id}",
        "session_id": record.session_id,
        "kind": "background_session",
        "participants": [
            participant.to_dict() for participant in _ordered_participants(participants)
        ],
        "participant_count": len(participants),
        "envelopes": [envelope.to_dict() for envelope in envelopes],
        "envelope_count": len(envelopes),
        "total_event_count": len(ordered_events),
        "cursor": last_event_id,
    }


def _base_participants(
    record: BackgroundSessionRecord,
) -> dict[str, SessionChannelParticipant]:
    agent_id = _agent_participant_id(record)
    title = record.title or record.goal[:80] or f"{record.engine} session"
    return {
        RUNTIME_PARTICIPANT_ID: SessionChannelParticipant(
            participant_id=RUNTIME_PARTICIPANT_ID,
            kind="runtime",
            label="SecondBrain runtime",
            metadata={"role": "orchestrator"},
        ),
        agent_id: SessionChannelParticipant(
            participant_id=agent_id,
            kind="agent",
            label=title,
            metadata={
                "engine": record.engine,
                "runner_kind": record.runner_kind,
                "provider": record.provider,
                "model": record.model,
            },
        ),
    }


def _ordered_participants(
    participants: dict[str, SessionChannelParticipant],
) -> list[SessionChannelParticipant]:
    order = {"runtime": 0, "agent": 1, "human": 2, "tool": 3}
    return sorted(
        participants.values(),
        key=lambda item: (order.get(item.kind, 99), item.participant_id),
    )


def _ensure_participant(
    participants: dict[str, SessionChannelParticipant],
    record: BackgroundSessionRecord,
    participant_id: str,
    event: _ProjectionEvent,
) -> None:
    if participant_id in participants:
        return
    participants[participant_id] = _participant_for_id(record, participant_id, event)


def _participant_for_id(
    record: BackgroundSessionRecord,
    participant_id: str,
    event: _ProjectionEvent,
) -> SessionChannelParticipant:
    if participant_id == _agent_participant_id(record):
        return _base_participants(record)[participant_id]
    if participant_id == RUNTIME_PARTICIPANT_ID:
        return _base_participants(record)[participant_id]
    if participant_id == LOCAL_OPERATOR_PARTICIPANT_ID:
        return SessionChannelParticipant(
            participant_id=participant_id,
            kind="human",
            label="Local operator",
            metadata={"role": "operator"},
        )
    if participant_id.startswith("tool:"):
        label = _tool_label(event.payload) or participant_id.removeprefix("tool:")
        return SessionChannelParticipant(
            participant_id=participant_id,
            kind="tool",
            label=label,
            metadata={"event_type": event.type},
        )
    return SessionChannelParticipant(
        participant_id=participant_id,
        kind="runtime",
        label=participant_id,
        metadata={"event_type": event.type},
    )


def _event_envelope(
    record: BackgroundSessionRecord,
    event: _ProjectionEvent,
) -> SessionChannelEnvelope:
    sender_id, recipient_ids = _route_event(record, event)
    return SessionChannelEnvelope(
        envelope_id=f"{event.session_id}:{event.event_id}",
        event_id=event.event_id,
        session_id=event.session_id,
        ts=event.ts,
        event_type=event.type,
        sender_id=sender_id,
        recipient_ids=recipient_ids,
        summary=_event_summary(event),
        payload=event.payload,
    )


def _route_event(
    record: BackgroundSessionRecord,
    event: _ProjectionEvent,
) -> tuple[str, list[str]]:
    agent_id = _agent_participant_id(record)
    event_type = event.type
    if event_type == "approval_required":
        return RUNTIME_PARTICIPANT_ID, [LOCAL_OPERATOR_PARTICIPANT_ID]
    if event_type == "approval_applied":
        return LOCAL_OPERATOR_PARTICIPANT_ID, [RUNTIME_PARTICIPANT_ID, agent_id]
    if event_type == "tool_call":
        return agent_id, [_tool_participant_id(event.payload)]
    if event_type in {"tool_result", "tool_outcome"}:
        return _tool_participant_id(event.payload), [agent_id, RUNTIME_PARTICIPANT_ID]
    if event_type in _AGENT_EVENT_TYPES:
        return agent_id, [RUNTIME_PARTICIPANT_ID]
    return RUNTIME_PARTICIPANT_ID, [agent_id]


_AGENT_EVENT_TYPES = {
    "completed",
    "retrieval",
    "sleep_time_consolidation",
    "sleep_time_reflection",
    "sleep_time_review_proposed",
    "step_progress",
    "thinking",
}


def _agent_participant_id(record: BackgroundSessionRecord) -> str:
    return f"agent:{record.session_id}"


def _tool_participant_id(payload: dict[str, Any]) -> str:
    label = _tool_label(payload) or "unknown"
    safe = "".join(ch if ch.isalnum() or ch in ".:-_" else "_" for ch in label)
    return f"tool:{safe[:80] or 'unknown'}"


def _tool_label(payload: dict[str, Any]) -> str:
    for key in ("tool_name", "tool", "name", "tool_id"):
        value = str(payload.get(key) or "").strip()
        if value:
            return value
    return ""


def _event_summary(event: _ProjectionEvent) -> str:
    payload = event.payload
    for key in ("summary_text", "reason", "text", "message", "description"):
        value = str(payload.get(key) or "").strip()
        if value:
            return _one_line(value, limit=180)
    status = str(payload.get("status") or "").strip()
    if status:
        return f"{event.type}: {status}"
    return event.type


def _coerce_event(
    record: BackgroundSessionRecord,
    event: SessionEvent | dict[str, Any],
    *,
    fallback_event_id: int,
) -> _ProjectionEvent:
    if isinstance(event, SessionEvent):
        return _ProjectionEvent(
            event_id=int(event.event_id),
            session_id=event.session_id,
            ts=event.ts,
            type=event.type,
            payload=event.payload if isinstance(event.payload, dict) else {},
        )

    payload = event.get("payload")
    if not isinstance(payload, dict):
        payload = _json_dict(event.get("payload_json"))
    return _ProjectionEvent(
        event_id=_int_or_default(event.get("event_id"), fallback_event_id),
        session_id=str(event.get("session_id") or record.session_id),
        ts=str(event.get("ts") or event.get("created_at") or ""),
        type=str(event.get("type") or event.get("event_type") or "event"),
        payload=payload,
    )


def _json_dict(value: Any) -> dict[str, Any]:
    if not isinstance(value, str) or not value.strip():
        return {}
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _int_or_default(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return default


def _one_line(text: str, *, limit: int) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: max(1, limit - 3)].rstrip() + "..."


__all__ = [
    "LOCAL_OPERATOR_PARTICIPANT_ID",
    "RUNTIME_PARTICIPANT_ID",
    "SessionChannelEnvelope",
    "SessionChannelParticipant",
    "background_session_channel_projection",
]
