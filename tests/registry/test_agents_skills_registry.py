from __future__ import annotations

from pathlib import Path

from brain.agent_builder.models import AgentManifest, CapabilitiesSpec
from brain.agent_builder.registry import AgentRegistry
from brain.config import get_settings
from brain.registry.agents_skills import (
    build_agents_skills_snapshot,
    persist_agents_skills_snapshot,
)
from brain.state import RegistrySnapshotStore


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _skill(skill_root: Path) -> None:
    _write(
        skill_root / "demo-skill" / "SKILL.md",
        """---
name: demo-skill
description: Demo skill for tests
version: 0.1.0
triggers:
  - demo
allowed-tools:
  - shell
---

# Demo skill

Use for demo tasks.
""",
    )


def test_build_agents_skills_snapshot_includes_layers_skills_and_agents(test_env, temp_dir) -> None:
    _ = test_env
    repo = temp_dir / "repo"
    nested = repo / "app" / "cli"
    nested.mkdir(parents=True)
    (repo / ".git").mkdir()
    _write(repo / "AGENTS.md", "root guidance")
    _write(repo / "app" / "AGENTS.md", "app guidance")
    _skill(repo / "skills")

    settings = get_settings()
    settings.skills.roots = [repo / "skills"]

    registry = AgentRegistry.from_settings(settings)
    registry.register_agent(
        AgentManifest(
            name="Demo Planner",
            capabilities=CapabilitiesSpec(intents=["planning"], tags=["demo"]),
        )
    )

    snapshot = build_agents_skills_snapshot(settings, cwd=nested)
    assert snapshot.scope == "agents_skills"
    assert len(snapshot.instruction_layers) == 2
    assert any(row.name == "demo-skill" for row in snapshot.skills)
    assert any(row.name == "Demo Planner" for row in snapshot.agents)

    persist_agents_skills_snapshot(settings, snapshot, snapshot_name="test")
    stored = RegistrySnapshotStore(settings.paths.db_path).get(
        scope="agents_skills", snapshot_name="test"
    )
    assert stored is not None
    assert stored.payload.get("instruction_fingerprint") == snapshot.instruction_fingerprint
