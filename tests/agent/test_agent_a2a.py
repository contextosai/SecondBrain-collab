"""Integration tests for AgentRuntime — A2A dispatch via registry.

Creates parent + child agents, routes via AgentRuntime.call_agent(),
verifies A2ABus envelope/trace correctness.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.a2a.bus import A2ABus
from brain.a2a.models import A2APart, A2AProtocolMessage, A2ASendMessageRequest
from brain.agent_builder.models import AgentManifest, CapabilitiesSpec
from brain.agent_builder.registry import AgentRegistry
from brain.agent_builder.runtime import AgentRuntime


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def registry(db_path: Path) -> AgentRegistry:
    return AgentRegistry(db_path=db_path)


@pytest.fixture
def runtime(db_path: Path) -> AgentRuntime:
    return AgentRuntime(
        db_path=db_path,
        from_agent_id="test-parent",
        ttl_seconds=60,
    )


@pytest.fixture
def bus(db_path: Path) -> A2ABus:
    return A2ABus(db_path=db_path)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _register(registry: AgentRegistry, name: str, intents: list[str]) -> AgentManifest:
    m = AgentManifest(
        name=name,
        description=f"{name} agent",
        capabilities=CapabilitiesSpec(intents=intents),
    )
    registry.register_agent(m)
    return m


# ---------------------------------------------------------------------------
# call_agent by id
# ---------------------------------------------------------------------------


def test_call_agent_by_id(registry: AgentRegistry, runtime: AgentRuntime, bus: A2ABus):
    child = _register(registry, "ChildAgent", ["do_work"])

    result = runtime.call_agent(child.id, intent="do_work", payload={"x": 1})

    assert result.status == "published"
    assert result.to_agent_id == child.id
    assert result.intent == "do_work"
    assert result.message_id
    assert result.trace_id


def test_call_agent_by_slug(registry: AgentRegistry, runtime: AgentRuntime, bus: A2ABus):
    child = _register(registry, "SlugTarget", ["process"])

    result = runtime.call_agent(child.slug, intent="process")

    assert result.status == "published"
    assert result.to_agent_id == child.id


def test_call_agent_not_found(runtime: AgentRuntime):
    result = runtime.call_agent("ghost-agent", intent="do_nothing")

    assert result.status == "error"
    assert result.error is not None
    assert "ghost-agent" in result.error


# ---------------------------------------------------------------------------
# call_by_intent (routing)
# ---------------------------------------------------------------------------


def test_call_by_intent_resolves(registry: AgentRegistry, runtime: AgentRuntime, bus: A2ABus):
    child = _register(registry, "IntentChild", ["summarise_doc"])

    result = runtime.call_by_intent("summarise_doc", payload={"doc": "text here"})

    assert result.status == "published"
    assert result.to_agent_id == child.id


def test_call_by_intent_no_match(runtime: AgentRuntime):
    result = runtime.call_by_intent("zzz_nonexistent_9999")
    assert result.status == "error"


# ---------------------------------------------------------------------------
# A2A message in the bus after call
# ---------------------------------------------------------------------------


def test_message_consumable_after_call(registry: AgentRegistry, runtime: AgentRuntime, bus: A2ABus):
    """After call_agent, child can consume the message from the bus."""
    child = _register(registry, "ConsumableChild", ["handle_request"])

    result = runtime.call_agent(child.id, intent="handle_request", payload={"req": "ok"})
    assert result.status == "published"

    # Consume from child's queue
    consumed = bus.consume(to_agent=child.id)
    assert consumed.message is not None
    msg = consumed.message
    assert msg.to_agent == child.id
    assert msg.from_agent == "test-parent"
    assert msg.task == "handle_request"


def test_send_message_is_idempotent_by_protocol_message_id(
    registry: AgentRegistry,
    runtime: AgentRuntime,
    bus: A2ABus,
):
    child = _register(registry, "IdempotentChild", ["dedupe_request"])
    request = A2ASendMessageRequest(
        message=A2AProtocolMessage(
            messageId="msg_idempotent_1",
            contextId="ctx_idempotent_1",
            role="ROLE_USER",
            parts=[A2APart(text="dedupe_request", mediaType="text/plain")],
        ),
        configuration={"returnImmediately": True, "historyLength": 10},
    )

    first = runtime.send_message(child.id, request)
    second = runtime.send_message(child.id, request)

    assert first.status == "submitted"
    assert second.status == "submitted"
    assert first.message_id == second.message_id
    assert first.task is not None
    assert second.task is not None
    assert first.task.id == second.task.id

    consumed = bus.consume(to_agent=child.id)
    assert consumed.reason == "ok"
    assert consumed.message is not None
    assert consumed.message.message_id == first.message_id
    assert bus.consume(to_agent=child.id).reason == "empty"


def test_send_message_continuation_retry_does_not_duplicate_history(
    registry: AgentRegistry,
    runtime: AgentRuntime,
):
    child = _register(registry, "ContinuationDedupeChild", ["draft", "revise"])
    initial = runtime.send_message(
        child.id,
        A2ASendMessageRequest(
            message=A2AProtocolMessage(
                messageId="msg_dedupe_initial",
                contextId="ctx_dedupe_continue",
                role="ROLE_USER",
                parts=[A2APart(text="draft", mediaType="text/plain")],
            ),
            configuration={"returnImmediately": True, "historyLength": 10},
        ),
    )
    assert initial.task is not None

    continuation = A2ASendMessageRequest(
        message=A2AProtocolMessage(
            messageId="msg_dedupe_continue",
            contextId="ctx_dedupe_continue",
            taskId=initial.task.id,
            role="ROLE_USER",
            parts=[A2APart(text="revise", mediaType="text/plain")],
        ),
        configuration={"returnImmediately": True, "historyLength": 10},
    )

    first = runtime.send_message(child.id, continuation)
    second = runtime.send_message(child.id, continuation)

    assert first.task is not None
    assert second.task is not None
    assert first.task.id == initial.task.id
    assert second.task.id == initial.task.id
    assert second.task.history is not None
    assert [message.message_id for message in second.task.history] == [
        "msg_dedupe_initial",
        "msg_dedupe_continue",
    ]


def test_envelope_in_payload(registry: AgentRegistry, runtime: AgentRuntime, bus: A2ABus):
    """Verify the A2AEnvelope is embedded in the message payload."""
    child = _register(registry, "EnvelopeChild", ["process_envelope"])

    runtime.call_agent(child.id, intent="process_envelope", payload={"data": 42})
    consumed = bus.consume(to_agent=child.id)
    assert consumed.message is not None

    payload = consumed.message.payload
    assert "envelope" in payload
    envelope = payload["envelope"]
    assert envelope["from_agent_id"] == "test-parent"
    assert envelope["to_agent_id"] == child.id
    assert envelope["intent"] == "process_envelope"
    assert envelope["trace_id"].startswith("tr_")


# ---------------------------------------------------------------------------
# sync_registry_to_cards
# ---------------------------------------------------------------------------


def test_sync_registry_to_cards(registry: AgentRegistry, runtime: AgentRuntime):
    """sync_registry_to_cards creates A2AAgentCards for all active agents."""
    from brain.a2a.agent_card import AgentCardRegistry

    _register(registry, "CardAgent1", ["task_a"])
    _register(registry, "CardAgent2", ["task_b"])

    count = runtime.sync_registry_to_cards()
    assert count == 2

    card_registry = AgentCardRegistry(db_path=runtime.db_path)
    cards = card_registry.list()
    card_ids = {c.agent_id for c in cards}

    all_agents = registry.list_agents()
    for m in all_agents:
        assert m.id in card_ids


# ---------------------------------------------------------------------------
# A2A parent → child subagent routing (functional)
# ---------------------------------------------------------------------------


def test_parent_calls_child_through_runtime(
    registry: AgentRegistry, runtime: AgentRuntime, bus: A2ABus
):
    """Simulate parent agent delegating to a registered child agent."""
    _register(registry, "ParentOrchestrator", ["orchestrate"])
    child = _register(registry, "ChildWorker", ["do_subtask"])

    # Parent calls child by intent
    result = runtime.call_agent(
        child.id,
        intent="do_subtask",
        payload={"job": "process_item", "item_id": 42},
        conversation_id="conv-test-123",
    )

    assert result.status == "published"
    assert result.to_agent_id == child.id

    consumed = bus.consume(to_agent=child.id)
    assert consumed.message is not None

    payload = consumed.message.payload
    assert payload["job"] == "process_item"
    assert payload["item_id"] == 42

    envelope = payload["envelope"]
    assert envelope["conversation_id"] == "conv-test-123"
    assert envelope["from_agent_id"] == "test-parent"


def test_call_agent_can_execute_registered_agent_inline(
    registry: AgentRegistry,
    db_path: Path,
):
    child = _register(registry, "InlineWorker", ["inline_work"])

    observed: dict[str, object] = {}

    def _fake_executor(manifest: AgentManifest, message):  # type: ignore[no-untyped-def]
        observed["agent_id"] = manifest.id
        observed["task"] = message.task
        observed["payload"] = dict(message.payload)
        return {
            "agent_id": manifest.id,
            "text": f"handled {message.task}",
        }

    runtime = AgentRuntime(
        db_path=db_path,
        from_agent_id="test-parent",
        ttl_seconds=60,
        local_executor=_fake_executor,
    )
    bus = A2ABus(db_path=db_path)

    result = runtime.call_agent(
        child.id,
        intent="inline_work",
        payload={"job": "sync"},
        execute_local=True,
    )

    assert result.status == "completed"
    assert result.execution is not None
    assert result.execution.status == "completed"
    assert result.execution.result == {
        "agent_id": child.id,
        "text": "handled inline_work",
    }
    assert observed["agent_id"] == child.id
    assert observed["task"] == "inline_work"

    task = bus.get_task(result.execution.task_id)
    assert task.status.state == "TASK_STATE_COMPLETED"
    assert task.artifacts is not None
    artifact_payload = task.artifacts[0].parts[0].data
    assert task.history is not None
    message = task.history[0]
    assert message.metadata["from_agent"] == "test-parent"
    assert artifact_payload["text"] == "handled inline_work"


def test_send_message_preserves_protocol_message_and_context(
    registry: AgentRegistry,
    db_path: Path,
):
    child = _register(registry, "ProtocolWorker", ["Summarize release notes"])
    runtime = AgentRuntime(
        db_path=db_path,
        from_agent_id="test-parent",
        ttl_seconds=60,
    )

    request = A2ASendMessageRequest(
        message=A2AProtocolMessage(
            messageId="msg_client_1",
            contextId="ctx_chat_1",
            role="ROLE_USER",
            parts=[
                A2APart(text="Summarize release notes", mediaType="text/plain"),
                A2APart(data={"topic": "release-notes"}, mediaType="application/json"),
            ],
            referenceTaskIds=["task_prior_1"],
        ),
        configuration={
            "historyLength": 5,
            "acceptedOutputModes": ["text/plain", "application/json"],
            "blocking": False,
        },
        metadata={"source": "test"},
    )

    result = runtime.send_message(child.id, request)

    assert result.status == "submitted"
    assert result.task is not None
    assert result.task.context_id == "ctx_chat_1"
    assert result.task.history is not None
    history_message = result.task.history[0]
    assert history_message.message_id == "msg_client_1"
    assert history_message.context_id == "ctx_chat_1"
    assert history_message.reference_task_ids == ["task_prior_1"]
    assert history_message.parts[0].text == "Summarize release notes"
    assert history_message.parts[1].data == {"topic": "release-notes"}


def test_send_message_can_continue_existing_task(
    registry: AgentRegistry,
    db_path: Path,
):
    child = _register(registry, "ProtocolWorkerFollowup", ["Summarize release notes"])
    runtime = AgentRuntime(
        db_path=db_path,
        from_agent_id="test-parent",
        ttl_seconds=60,
    )

    first = runtime.send_message(
        child.id,
        A2ASendMessageRequest(
            message=A2AProtocolMessage(
                messageId="msg_client_1",
                contextId="ctx_chat_2",
                role="ROLE_USER",
                parts=[A2APart(text="Summarize release notes", mediaType="text/plain")],
            ),
            configuration={"historyLength": 10},
        ),
    )
    assert first.status == "submitted"
    assert first.task is not None

    follow_up = runtime.send_message(
        child.id,
        A2ASendMessageRequest(
            message=A2AProtocolMessage(
                messageId="msg_client_2",
                taskId=first.task.id,
                role="ROLE_USER",
                parts=[
                    A2APart(text="Add customer impact", mediaType="text/plain"),
                    A2APart(data={"audience": "customers"}, mediaType="application/json"),
                ],
            ),
            configuration={"historyLength": 10},
        ),
    )

    assert follow_up.status == "submitted"
    assert follow_up.message_id == first.message_id
    assert follow_up.task is not None
    assert follow_up.task.id == first.task.id
    assert follow_up.task.context_id == "ctx_chat_2"
    assert follow_up.task.history is not None
    assert [message.message_id for message in follow_up.task.history] == [
        "msg_client_1",
        "msg_client_2",
    ]
    assert follow_up.task.history[1].parts[0].text == "Add customer impact"
    assert follow_up.task.history[1].parts[1].data == {"audience": "customers"}
