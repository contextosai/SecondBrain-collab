"""A2A contract validation tests."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from brain.a2a import A2AAgentCard, A2AMessage, A2APart, A2APushNotificationConfig, A2ATaskState


def test_a2a_message_requires_core_fields() -> None:
    with pytest.raises(ValidationError):
        A2AMessage(  # type: ignore[call-arg]
            from_agent="planner",
            to_agent="",
            task="",
        )


def test_a2a_agent_card_model() -> None:
    card = A2AAgentCard.local(
        agent_id="agent.research.v1",
        name="Research Agent",
        endpoint="internal://a2a/research",
        capability_labels=["summarize", "retrieve"],
        agent_urn="agent:secondbrain/research@1.0.0",
    )
    assert card.agent_id == "agent.research.v1"
    assert card.agent_urn == "agent:secondbrain/research@1.0.0"
    assert "retrieve" in card.skill_names
    assert card.primary_interface is not None
    assert card.primary_interface.protocol_binding == "SECOND_BRAIN_LOCAL"
    assert card.metadata["identity"]["agentUrn"] == "agent:secondbrain/research@1.0.0"
    assert card.metadata["identity"]["localAgentId"] == "agent.research.v1"
    assert card.metadata["identity"]["localBinding"] == "SECOND_BRAIN_LOCAL"
    protocol_card = card.protocol_card()
    assert "agent_id" not in protocol_card
    assert protocol_card["agentUrn"] == "agent:secondbrain/research@1.0.0"
    assert protocol_card["metadata"]["identity"]["protocol"] == "A2A"
    assert protocol_card["supportedInterfaces"][0]["url"] == "internal://a2a/research"


def test_a2a_part_requires_exactly_one_content_shape() -> None:
    with pytest.raises(ValidationError):
        A2APart(text="hello", data={"x": 1})


def test_a2a_push_notification_config_requires_http_webhook_url() -> None:
    with pytest.raises(ValidationError):
        A2APushNotificationConfig(taskId="task_1", url="file:///tmp/hook")
    with pytest.raises(ValidationError):
        A2APushNotificationConfig(taskId="task_1", url="http://localhost:8080/hook")
    with pytest.raises(ValidationError):
        A2APushNotificationConfig(taskId="task_1", url="http://127.0.0.1:8080/hook")


def test_a2a_message_projects_to_protocol_task() -> None:
    message = A2AMessage(
        from_agent="planner",
        to_agent="researcher",
        task="Summarize the latest release notes",
        payload={"topic": "release-notes"},
        correlation_id="corr_123",
        status="in_progress",
        attempt=1,
    )

    projected_task = message.to_task()
    assert projected_task.id == f"task_{message.message_id}"
    assert projected_task.context_id == "corr_123"
    assert projected_task.status.state == A2ATaskState.WORKING
    assert projected_task.history[0].parts[0].text == "Summarize the latest release notes"
    assert projected_task.history[0].parts[1].data == {"topic": "release-notes"}
