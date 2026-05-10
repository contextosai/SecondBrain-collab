"""Institutional protocol registry tests."""

from __future__ import annotations

from brain.config import get_settings
from brain.institutional import (
    AgentRole,
    DecisionRight,
    MemoryWriteItem,
    MemoryWriteProposal,
    load_role_protocols,
)


def test_role_protocol_registry_loads_default_protocol() -> None:
    settings = get_settings()
    registry = load_role_protocols(settings.control_plane.role_protocol_registry_path)

    protocol = registry.get_protocol()
    assert protocol.protocol_id == "constitutional_society_v1"
    assert registry.allows(AgentRole.EXECUTOR, DecisionRight.EXECUTE) is True
    assert registry.allows(AgentRole.PLANNER, DecisionRight.EXECUTE) is False
    assert registry.allows(AgentRole.MEMORY_STEWARD, DecisionRight.PERSIST) is True


def test_role_protocol_registry_sanitizes_invalid_memory_write_items() -> None:
    settings = get_settings()
    registry = load_role_protocols(settings.control_plane.role_protocol_registry_path)

    proposal = MemoryWriteProposal(
        task_id="tg_protocol_memory_1",
        items=[
            MemoryWriteItem(
                statement="Persist a governed institutional memory.",
                memory_type="institutional",
                owner=AgentRole.MEMORY_STEWARD,
            ),
            MemoryWriteItem(
                statement="Executor should not persist durable memory.",
                memory_type="institutional",
                owner=AgentRole.EXECUTOR,
            ),
        ],
    )

    sanitized, violations = registry.sanitize_memory_write_proposal(proposal)

    assert len(sanitized.items) == 1
    assert sanitized.items[0].owner == AgentRole.MEMORY_STEWARD
    assert any("owner_role=executor" in violation for violation in violations)
