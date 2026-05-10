"""Combined registry models for AGENTS layers, skills, and agents."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class InstructionRegistryEntry(BaseModel):
    path: str
    kind: str
    content_hash: str


class SkillRegistryEntry(BaseModel):
    name: str
    description: str = ""
    version: str = "0.1.0"
    path: str
    content_hash: str = ""
    triggers: list[str] = Field(default_factory=list)
    allowed_tools: list[str] = Field(default_factory=list)
    required_tools: list[str] = Field(default_factory=list)
    trust_level: str = "local"
    safety_class: str = "standard"
    examples: list[dict[str, Any]] = Field(default_factory=list)
    tests: list[dict[str, Any]] = Field(default_factory=list)
    performance: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)


class AgentRegistryEntry(BaseModel):
    agent_id: str
    slug: str
    name: str
    version: str
    description: str = ""
    status: str = "active"
    intents: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


class AgentsSkillsRegistrySnapshot(BaseModel):
    scope: str = "agents_skills"
    repo_root: str | None = None
    cwd: str
    generated_at: str = Field(default_factory=_utc_now)
    instruction_fingerprint: str = ""
    skills_fingerprint: str = ""
    agents_fingerprint: str = ""
    instruction_layers: list[InstructionRegistryEntry] = Field(default_factory=list)
    skills: list[SkillRegistryEntry] = Field(default_factory=list)
    agents: list[AgentRegistryEntry] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
