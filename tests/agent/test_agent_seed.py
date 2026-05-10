"""Tests for brain.agent_builder.seed — built-in agent seeding."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from brain.agent_builder.registry import AgentRegistry
from brain.agent_builder.seed import _stamp_path, is_seeded, seed_builtin_agents


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def settings(tmp_path: Path, db_path: Path):
    """Minimal settings stub that seed_builtin_agents() accepts."""
    paths = SimpleNamespace(
        state_dir=tmp_path,
        db_path=db_path,
    )
    # Build a minimal agents.profiles from the real YAML so harness tests pass
    from brain.config import get_settings

    try:
        real = get_settings()
        agents_ns = real.agents
    except Exception:
        agents_ns = SimpleNamespace(profiles={})
    return SimpleNamespace(paths=paths, agents=agents_ns)


@pytest.fixture()
def registry(db_path: Path) -> AgentRegistry:
    return AgentRegistry(db_path=db_path)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_seed_is_idempotent(settings, registry):
    """Calling seed_builtin_agents twice → 0 on the second call."""
    first = seed_builtin_agents(settings)
    assert first > 0, "First seed should register at least one agent"

    second = seed_builtin_agents(settings)
    assert second == 0, "Second seed (no force) should be a no-op"


def test_all_harness_profiles_registered(settings, registry):
    """After seeding, the harness tag yields ≥9 entries; DefaultAgent is present."""
    seed_builtin_agents(settings)

    harness_agents = registry.list_agents(tags=["harness"])
    assert len(harness_agents) >= 9, f"Expected ≥9 harness agents, got {len(harness_agents)}"
    names = {a.name for a in harness_agents}
    assert "DefaultAgent" in names, f"DefaultAgent missing from {names}"


def test_travel_coordinator_has_subagents(settings, registry):
    """The travel coordinator should have ≥13 sub-agent children."""
    seed_builtin_agents(settings)

    coordinator = registry.get_agent("agent-builtin-travel-coordinator")
    assert coordinator is not None, "Travel coordinator not found in registry"
    assert len(coordinator.subagents.children) >= 13, (
        f"Expected ≥13 sub-agents, got {len(coordinator.subagents.children)}"
    )


def test_meeting_orchestrator_has_subagents(settings, registry):
    """The meeting orchestrator should have exactly 4 sub-agent children."""
    seed_builtin_agents(settings)

    orchestrator = registry.get_agent("agent-builtin-meeting-orchestrator")
    assert orchestrator is not None, "Meeting orchestrator not found in registry"
    assert len(orchestrator.subagents.children) == 4, (
        f"Expected 4 sub-agents, got {len(orchestrator.subagents.children)}"
    )


def test_force_reseeds(settings, registry):
    """After deleting the stamp, force=True should re-seed successfully."""
    seed_builtin_agents(settings)
    assert is_seeded(settings.paths.state_dir)

    # Remove the stamp to simulate a "not yet seeded" state, then force re-seed
    _stamp_path(settings.paths.state_dir).unlink()
    assert not is_seeded(settings.paths.state_dir)

    count = seed_builtin_agents(settings, force=True)
    assert count > 0, "force=True should return > 0 even if agents already in DB"
    assert is_seeded(settings.paths.state_dir)

    # Verify agents are still queryable after re-seed
    all_agents = registry.list_agents()
    assert len(all_agents) > 0
