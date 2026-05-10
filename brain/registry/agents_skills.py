"""Composition helpers for the shared AGENTS / skills / agents registry view."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from brain.agent.instructions import load_layered_instructions
from brain.agent_builder.registry import AgentRegistry
from brain.skills.discovery import resolve_skill_roots
from brain.skills.models import SkillManifest
from brain.skills.registry import SkillRegistry
from brain.state import RegistrySnapshotStore

from .models import (
    AgentRegistryEntry,
    AgentsSkillsRegistrySnapshot,
    InstructionRegistryEntry,
    SkillRegistryEntry,
)


def build_agents_skills_snapshot(
    settings: Any,
    *,
    cwd: Path | None = None,
    include_archived_agents: bool = False,
) -> AgentsSkillsRegistrySnapshot:
    resolved_cwd = (cwd or Path.cwd()).resolve()
    layered = load_layered_instructions(cwd=resolved_cwd)
    skill_roots = resolve_skill_roots(
        list(settings.skills.roots),
        include_codex_home=bool(settings.skills.include_codex_home),
        cwd=resolved_cwd,
    )
    skill_registry = SkillRegistry(
        db_path=settings.paths.db_path if settings.skills.persist_registry else None
    )
    manifests = skill_registry.refresh(skill_roots)

    agent_registry = AgentRegistry.from_settings(settings)
    agents = agent_registry.list_agents(status=None if include_archived_agents else "active")

    instruction_rows = [
        InstructionRegistryEntry(
            path=str(layer.path),
            kind=layer.kind,
            content_hash=layer.content_hash,
        )
        for layer in layered.layers
    ]
    skill_rows = [_skill_entry(item) for item in manifests]
    agent_rows = [
        AgentRegistryEntry(
            agent_id=agent.id,
            slug=agent.slug,
            name=agent.name,
            version=agent.version,
            description=agent.description,
            status="active",
            intents=list(agent.capabilities.intents),
            tags=list(agent.capabilities.tags),
        )
        for agent in agents
    ]
    return AgentsSkillsRegistrySnapshot(
        repo_root=str(layered.repo_root) if layered.repo_root is not None else None,
        cwd=str(resolved_cwd),
        instruction_fingerprint=layered.fingerprint,
        skills_fingerprint=_fingerprint(
            f"{row.name}:{row.content_hash}:{row.path}" for row in skill_rows
        ),
        agents_fingerprint=_fingerprint(
            f"{row.agent_id}:{row.version}:{','.join(row.intents)}:{','.join(row.tags)}"
            for row in agent_rows
        ),
        instruction_layers=instruction_rows,
        skills=skill_rows,
        agents=agent_rows,
        metadata={
            "skill_roots": [str(root) for root in skill_roots],
            "skill_count": len(skill_rows),
            "agent_count": len(agent_rows),
        },
    )


def persist_agents_skills_snapshot(
    settings: Any,
    snapshot: AgentsSkillsRegistrySnapshot,
    *,
    snapshot_name: str = "active",
    source: str = "agents.registry_snapshot",
    description: str | None = None,
) -> None:
    store = RegistrySnapshotStore(settings.paths.db_path)
    store.set(
        scope=snapshot.scope,
        snapshot_name=snapshot_name,
        payload=snapshot.model_dump(mode="json"),
        source=source,
        description=description,
    )


def build_skill_registry_payload(settings: Any, *, cwd: Path | None = None) -> dict[str, Any]:
    return build_skill_registry_payload_for_roots(
        settings,
        roots=None,
        cwd=cwd,
    )


def build_skill_registry_payload_for_roots(
    settings: Any,
    *,
    roots: list[Path] | None,
    cwd: Path | None = None,
) -> dict[str, Any]:
    resolved_cwd = (cwd or Path.cwd()).resolve()
    resolved_roots = resolve_skill_roots(
        roots or list(settings.skills.roots),
        include_codex_home=bool(settings.skills.include_codex_home),
        cwd=resolved_cwd,
    )
    registry = SkillRegistry(
        db_path=settings.paths.db_path if settings.skills.persist_registry else None
    )
    manifests = registry.refresh(resolved_roots)
    rows = [_skill_entry(item) for item in manifests]
    return {
        "roots": [str(root) for root in resolved_roots],
        "skills_fingerprint": _fingerprint(f"{row.name}:{row.content_hash}" for row in rows),
        "count": len(rows),
        "skills": [row.model_dump(mode="json") for row in rows],
    }


def _skill_entry(manifest: SkillManifest) -> SkillRegistryEntry:
    return SkillRegistryEntry(
        name=manifest.name,
        description=manifest.description,
        version=manifest.frontmatter.version,
        path=str(manifest.path),
        content_hash=manifest.content_hash,
        triggers=list(manifest.frontmatter.triggers),
        allowed_tools=list(manifest.frontmatter.allowed_tools),
        required_tools=list(manifest.required_tools),
        trust_level=manifest.trust_level,
        safety_class=manifest.safety_class,
        examples=list(manifest.frontmatter.examples),
        tests=list(manifest.frontmatter.tests),
        performance=dict(manifest.frontmatter.performance),
        metadata=dict(manifest.frontmatter.metadata),
    )


def _fingerprint(parts: Any) -> str:
    payload = "|".join(str(item) for item in parts if str(item))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16] if payload else ""
