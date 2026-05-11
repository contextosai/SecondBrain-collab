"""Protocol-oriented A2A operations tests."""

from __future__ import annotations

import json

import pytest

from brain.a2a import (
    A2AAgentCard,
    A2AAgentCardSigner,
    A2ABus,
    A2AGetTaskRequest,
    A2AListTasksRequest,
    A2APart,
    A2AProtocolMessage,
    A2AStreamResponse,
    A2ATaskState,
)
from brain.state import EventLog, run_migrations

pytestmark = [pytest.mark.slow]


def test_a2a_protocol_message_requires_parts() -> None:
    with pytest.raises(Exception):
        A2AProtocolMessage(role="ROLE_USER", parts=[])


def test_a2a_stream_response_requires_exactly_one_payload() -> None:
    with pytest.raises(Exception):
        A2AStreamResponse()

    message = A2AProtocolMessage(
        role="ROLE_USER",
        parts=[A2APart(text="hello", mediaType="text/plain")],
    )
    payload = A2AStreamResponse(message=message)
    assert payload.message is not None


def test_a2a_agent_card_sign_and_verify(test_env) -> None:
    signer = A2AAgentCardSigner(state_dir=test_env["state"])
    card = A2AAgentCard.local(
        agent_id="agent.signing.1",
        name="Signing Agent",
        endpoint="internal://a2a/signing",
        capability_labels=["sign", "verify"],
    )
    signed = signer.sign_card(card.protocol_card())
    verified = signer.verify_card(signed)
    assert verified.ok is True
    assert signed["signatures"][0]["protected"]
    assert signed["signatures"][0]["signature"]
    assert signed["signatures"][0]["header"]["issuedAt"].endswith("Z")
    assert "sig" not in signed["signatures"][0]
    assert signer.key_path.stat().st_mode & 0o777 == 0o600

    tampered = dict(signed)
    tampered["name"] = "Tampered"
    assert signer.verify_card(tampered).ok is False


def test_a2a_bus_protocol_ops_cover_get_list_cancel_and_push_configs(test_env) -> None:
    db_path = test_env["state"] / "events.db"
    run_migrations(db_path)
    bus = A2ABus(db_path=db_path, event_log=EventLog(db_path), max_attempts=3)

    first_id = bus.publish(
        from_agent="planner",
        to_agent="worker",
        task="Draft first summary",
        payload={"kind": "summary"},
        correlation_id="ctx_ops_1",
    )
    second_id = bus.publish(
        from_agent="planner",
        to_agent="worker",
        task="Draft second summary",
        payload={"kind": "summary"},
        correlation_id="ctx_ops_2",
    )

    fetched = bus.get_task(A2AGetTaskRequest(id=f"task_{first_id}", historyLength=1))
    assert fetched.id == f"task_{first_id}"
    assert fetched.status.state == A2ATaskState.SUBMITTED
    assert fetched.history is not None
    assert len(fetched.history) == 1

    listed = bus.list_tasks(
        A2AListTasksRequest(contextId="ctx_ops_1", pageSize=10, historyLength=0)
    )
    assert listed.total_size == 1
    assert listed.tasks[0].id == f"task_{first_id}"
    assert listed.tasks[0].history is None
    assert listed.next_page_token == ""

    stream = bus.subscribe_to_task(f"task_{first_id}")
    assert stream[0].task is not None
    assert stream[1].status_update is not None

    canceled = bus.cancel_task(f"task_{second_id}")
    assert canceled.status.state == A2ATaskState.CANCELED

    consumed = bus.consume(to_agent="worker")
    assert consumed.message is not None
    assert consumed.message.message_id == first_id
    assert bus.ack(message_id=first_id, result={"status": "done"}) is True

    completed = bus.list_tasks(
        A2AListTasksRequest(status=A2ATaskState.COMPLETED, pageSize=10, includeArtifacts=True)
    )
    assert completed.total_size >= 1
    assert any(task.id == f"task_{first_id}" for task in completed.tasks)
    finished = next(task for task in completed.tasks if task.id == f"task_{first_id}")
    assert finished.artifacts is not None
    assert finished.artifacts[0].parts[0].data == {"status": "done"}

    terminal_stream = bus.build_task_stream(f"task_{first_id}")
    assert terminal_stream[0].task is not None
    assert terminal_stream[1].status_update is not None
    assert terminal_stream[2].artifact_update is not None

    with pytest.raises(ValueError):
        bus.subscribe_to_task(f"task_{first_id}")

    push = bus.create_push_notification_config(
        task_id=f"task_{first_id}",
        url="https://client.example.com/a2a/webhook",
        token="tok_123",
        authentication={"scheme": "Bearer", "credentials": "secret"},
        metadata={"source": "test"},
    )
    assert push.task_id == f"task_{first_id}"
    fetched_push = bus.get_push_notification_config(task_id=f"task_{first_id}", config_id=push.id)
    assert fetched_push is not None
    assert fetched_push.authentication is not None
    assert fetched_push.authentication.scheme == "Bearer"

    listed_push = bus.list_push_notification_configs(task_id=f"task_{first_id}", page_size=10)
    assert listed_push.total_size == 1
    assert listed_push.configs[0].id == push.id

    deleted = bus.delete_push_notification_config(task_id=f"task_{first_id}", config_id=push.id)
    assert deleted is True
    assert bus.get_push_notification_config(task_id=f"task_{first_id}", config_id=push.id) is None


def test_a2a_push_notification_config_delivers_task_state_updates(
    monkeypatch,
    test_env,
) -> None:
    db_path = test_env["state"] / "events.db"
    run_migrations(db_path)
    bus = A2ABus(
        db_path=db_path,
        event_log=EventLog(db_path),
        max_attempts=3,
        push_delivery_inline=True,
    )

    calls: list[dict[str, object]] = []

    class _FakeResponse:
        status = 202

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            _ = (exc_type, exc, tb)
            return False

        def getcode(self) -> int:
            return 202

    def _fake_urlopen(request, timeout=0):  # noqa: ANN001
        calls.append(
            {
                "url": request.full_url,
                "timeout": timeout,
                "headers": {key.lower(): value for key, value in request.header_items()},
                "payload": json.loads(request.data.decode("utf-8")),
            }
        )
        return _FakeResponse()

    monkeypatch.setattr("brain.a2a.push_delivery.urllib.request.urlopen", _fake_urlopen)

    message_id = bus.publish(
        from_agent="planner",
        to_agent="worker",
        task="Draft summary",
        payload={"kind": "summary"},
        correlation_id="ctx_push_1",
    )
    task_id = f"task_{message_id}"

    config = bus.create_push_notification_config(
        task_id=task_id,
        url="https://client.example.com/a2a/webhook",
        token="tok_123",
        authentication={"scheme": "Bearer", "credentials": "secret"},
        metadata={"source": "test"},
    )
    assert config.task_id == task_id
    assert calls == []

    consumed = bus.consume(to_agent="worker")
    assert consumed.message is not None
    assert len(calls) == 1
    assert calls[0]["url"] == "https://client.example.com/a2a/webhook"
    assert calls[0]["headers"]["content-type"] == "application/a2a+json"
    assert calls[0]["headers"]["a2a-version"] == "1.0"
    assert calls[0]["headers"]["authorization"] == "Bearer secret"
    working_payload = calls[0]["payload"]
    assert working_payload["task"]["status"]["state"] == "TASK_STATE_WORKING"

    assert bus.ack(message_id=message_id, result={"status": "done"}) is True
    assert len(calls) == 2
    completed_payload = calls[1]["payload"]
    assert completed_payload["task"]["status"]["state"] == "TASK_STATE_COMPLETED"
    assert completed_payload["task"]["artifacts"][0]["parts"][0]["data"] == {"status": "done"}


def test_a2a_push_notification_config_create_does_not_call_webhook(
    monkeypatch,
    test_env,
) -> None:
    db_path = test_env["state"] / "events.db"
    run_migrations(db_path)
    bus = A2ABus(db_path=db_path, event_log=EventLog(db_path), max_attempts=3)

    def _unexpected_urlopen(request, timeout=0):  # noqa: ANN001
        _ = (request, timeout)
        raise AssertionError("push config registration must not deliver a webhook")

    monkeypatch.setattr("brain.a2a.push_delivery.urllib.request.urlopen", _unexpected_urlopen)

    message_id = bus.publish(
        from_agent="planner",
        to_agent="worker",
        task="Draft summary",
        payload={"kind": "summary"},
        correlation_id="ctx_push_create_1",
    )
    config = bus.create_push_notification_config(
        task_id=f"task_{message_id}",
        url="https://client.example.com/a2a/webhook",
        token="tok_123",
        authentication={"scheme": "Bearer", "credentials": "secret"},
        metadata={"source": "test"},
    )

    assert config.task_id == f"task_{message_id}"
