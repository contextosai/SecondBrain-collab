"""Tests for the Teams gateway channel adapter."""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from brain.channels.teams import TeamsChannelAdapter
from brain.connectors.teams_bot import normalize_activity, split_reply_activities
from brain.gateway.gateway import GatewayReply

pytestmark = [pytest.mark.integration]


def _activity(text: str = "<at>SecondBrain</at> summarize this") -> dict:
    return {
        "type": "message",
        "id": "activity1",
        "serviceUrl": "https://smba.trafficmanager.net/emea/",
        "channelId": "msteams",
        "from": {"id": "user1", "name": "Ada"},
        "recipient": {"id": "bot1", "name": "SecondBrain"},
        "conversation": {"id": "conv1"},
        "channelData": {"tenant": {"id": "tenant1"}},
        "text": text,
        "entities": [{"type": "mention", "text": "<at>SecondBrain</at>"}],
    }


def test_teams_activity_normalizes_to_gateway_turn() -> None:
    turn = normalize_activity(_activity())

    assert turn.is_message is True
    assert turn.text == "summarize this"
    assert turn.conversation_reference.tenant_id == "tenant1"
    assert turn.conversation_reference.conversation_id == "conv1"
    assert turn.session_id().startswith("teams_")


def test_teams_reply_activities_split_text_and_attachments() -> None:
    rows = split_reply_activities(
        "done",
        reply_to_id="activity1",
        attachments=[{"contentType": "application/vnd.microsoft.card.adaptive"}],
    )

    assert len(rows) == 2
    assert rows[0]["text"] == "done"
    assert rows[0]["replyToId"] == "activity1"
    assert rows[1]["attachments"][0]["contentType"] == "application/vnd.microsoft.card.adaptive"


def test_teams_channel_adapter_dispatches_gateway_envelope(test_env) -> None:
    adapter = TeamsChannelAdapter(
        host="127.0.0.1",
        port=3978,
        state_dir=test_env["state"],
        auth_mode="token",
        auth_token="secret",
    )
    seen = {}

    async def handle(envelope):
        seen["envelope"] = envelope
        return GatewayReply(text="handled", session_id="main:p:user1", agent_id="main")

    adapter._on_message = handle
    client = TestClient(adapter.app)

    unauthorized = client.post("/api/messages", json=_activity())
    assert unauthorized.status_code == 401

    response = client.post(
        "/api/messages",
        headers={"Authorization": "Bearer secret"},
        json=_activity(),
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["accepted"] is True
    assert payload["reply_activities"][0]["text"] == "handled"
    envelope = seen["envelope"]
    assert envelope.channel == "teams"
    assert envelope.text == "summarize this"
    assert envelope.metadata["tenant_id"] == "tenant1"
    assert envelope.metadata["idempotency_key"] == "teams:msteams:activity1"


def test_teams_channel_adapter_sends_with_stored_reference(test_env, monkeypatch) -> None:
    adapter = TeamsChannelAdapter(
        host="127.0.0.1",
        port=3978,
        state_dir=test_env["state"],
        auth_mode="none",
    )

    async def handle(envelope):
        return GatewayReply(text="handled", session_id="main:p:user1", agent_id="main")

    adapter._on_message = handle
    client = TestClient(adapter.app)
    response = client.post("/api/messages", json=_activity())
    assert response.status_code == 200
    reference_key = response.json()["conversation_reference"]["key"]
    sent = []

    monkeypatch.setenv("TEAMS_BOT_APP_ID", "app1")
    monkeypatch.setenv("TEAMS_BOT_APP_PASSWORD", "password1")
    monkeypatch.setattr(
        "brain.channels.teams.request_bot_connector_token",
        lambda *, app_id, password: f"token:{app_id}:{password}",
    )
    monkeypatch.setattr(
        "brain.channels.teams.send_bot_connector_activity",
        lambda reference, activity, *, token: sent.append(
            {
                "conversation_id": reference.conversation_id,
                "activity": activity,
                "token": token,
            }
        ),
    )

    asyncio.run(adapter.send(reference_key, "proactive update"))

    assert sent == [
        {
            "conversation_id": "conv1",
            "activity": {
                "type": "message",
                "text": "proactive update",
            },
            "token": "token:app1:password1",
        }
    ]
