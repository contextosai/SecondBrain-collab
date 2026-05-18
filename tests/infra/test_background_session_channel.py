"""Tests for background session channel projections."""

from __future__ import annotations

import pytest

from brain.background_sessions.models import (
    BackgroundSessionRecord,
    BackgroundSessionStartRequest,
)
from brain.background_sessions.runtime import start_background_session
from brain.background_sessions.session_channel import (
    LOCAL_OPERATOR_PARTICIPANT_ID,
    RUNTIME_PARTICIPANT_ID,
    background_session_channel_projection,
)
from brain.chat.session_store import SessionEvent, SessionStore
from brain.serve.payloads import session_detail_payload
from brain.serve.services import build_services

pytestmark = [pytest.mark.integration]


def _event(event_id: int, event_type: str, payload: dict[str, object]) -> SessionEvent:
    return SessionEvent(
        event_id=event_id,
        session_id="bg_channel",
        ts=f"2026-01-01T00:00:0{event_id}+00:00",
        type=event_type,
        payload=payload,
    )


def test_channel_projection_routes_events_to_stable_participants() -> None:
    record = BackgroundSessionRecord(
        session_id="bg_channel",
        engine="native",
        runner_kind="agentic",
        title="Inspect repository",
        goal="Inspect repository",
        provider="openai",
        model="test-model",
    )
    projection = background_session_channel_projection(
        record,
        [
            _event(1, "session_state", {"status": "running"}),
            _event(2, "approval_required", {"reason": "Needs operator approval"}),
            _event(3, "approval_applied", {"request_id": "apr_1"}),
            _event(4, "tool_call", {"tool_name": "repo.inspect"}),
            _event(5, "tool_outcome", {"tool_name": "repo.inspect", "status": "ok"}),
            _event(6, "completed", {"text": "Done"}),
        ],
    )

    participants = {item["participant_id"]: item for item in projection["participants"]}
    envelopes = {item["event_type"]: item for item in projection["envelopes"]}

    assert projection["channel_id"] == "session:bg_channel"
    assert projection["cursor"] == 6
    assert participants[RUNTIME_PARTICIPANT_ID]["kind"] == "runtime"
    assert participants["agent:bg_channel"]["metadata"]["runner_kind"] == "agentic"
    assert participants[LOCAL_OPERATOR_PARTICIPANT_ID]["kind"] == "human"
    assert participants["tool:repo.inspect"]["kind"] == "tool"
    assert envelopes["approval_required"]["sender_id"] == RUNTIME_PARTICIPANT_ID
    assert envelopes["approval_required"]["recipient_ids"] == [LOCAL_OPERATOR_PARTICIPANT_ID]
    assert envelopes["approval_applied"]["sender_id"] == LOCAL_OPERATOR_PARTICIPANT_ID
    assert envelopes["tool_call"]["recipient_ids"] == ["tool:repo.inspect"]
    assert envelopes["tool_outcome"]["sender_id"] == "tool:repo.inspect"
    assert envelopes["completed"]["sender_id"] == "agent:bg_channel"


def test_channel_projection_accepts_serialized_event_dicts() -> None:
    record = BackgroundSessionRecord(
        session_id="bg_channel",
        engine="native",
        runner_kind="agentic",
        title="Inspect repository",
        goal="Inspect repository",
    )
    projection = background_session_channel_projection(
        record,
        [
            {
                "event_id": 10,
                "session_id": "bg_channel",
                "ts": "2026-01-01T00:00:10+00:00",
                "type": "approval_required",
                "payload": {"reason": "Pause for review."},
            },
            {
                "event_id": 11,
                "session_id": "bg_channel",
                "ts": "2026-01-01T00:00:11+00:00",
                "event_type": "tool_outcome",
                "payload_json": '{"tool_name": "repo.inspect", "status": "ok"}',
            },
        ],
    )

    assert projection["cursor"] == 11
    envelopes = {item["event_type"]: item for item in projection["envelopes"]}
    assert envelopes["approval_required"]["recipient_ids"] == [LOCAL_OPERATOR_PARTICIPANT_ID]
    assert envelopes["tool_outcome"]["sender_id"] == "tool:repo.inspect"
    assert envelopes["tool_outcome"]["payload"]["status"] == "ok"


def test_session_detail_payload_includes_background_channel(test_env) -> None:
    _ = test_env
    services = build_services(enforce_approvals=True)
    record = start_background_session(
        services=services,
        request=BackgroundSessionStartRequest(
            session_id="bg_channel_payload",
            goal="Inspect repository status",
            engine="native",
            runner_kind="agentic",
            detach=False,
        ),
        schedule=False,
    )
    SessionStore(services.event_log).append_event(
        record.session_id,
        "approval_required",
        {"request_id": "apr_channel", "reason": "Pause for operator review."},
    )

    payload = session_detail_payload(services, record.session_id)
    channel = payload["channel"]

    assert channel["session_id"] == record.session_id
    assert channel["total_event_count"] >= 3
    assert {item["participant_id"] for item in channel["participants"]} >= {
        RUNTIME_PARTICIPANT_ID,
        "agent:bg_channel_payload",
        LOCAL_OPERATOR_PARTICIPANT_ID,
    }
    assert any(
        envelope["event_type"] == "approval_required"
        and envelope["recipient_ids"] == [LOCAL_OPERATOR_PARTICIPANT_ID]
        for envelope in channel["envelopes"]
    )
