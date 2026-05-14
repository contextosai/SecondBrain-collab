"""Environment task manifest loading."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from pydantic import Field, field_validator

from brain.environments.models import Action, EnvironmentBaseModel, TaskSpec, VerifierSpec


class EnvironmentTaskManifest(EnvironmentBaseModel):
    """Portable task manifest for one environment episode."""

    schema_version: str = "secondbrain.environment_task.v1"
    env_id: str = Field(..., min_length=1)
    task: TaskSpec | None = None
    reset_options: dict[str, Any] = Field(default_factory=dict)
    verifiers: list[VerifierSpec] = Field(default_factory=list)
    actions: list[Action] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("schema_version")
    @classmethod
    def _validate_schema_version(cls, value: str) -> str:
        cleaned = value.strip()
        if cleaned != "secondbrain.environment_task.v1":
            raise ValueError("schema_version must be secondbrain.environment_task.v1")
        return cleaned

    @field_validator("env_id")
    @classmethod
    def _validate_env_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("env_id must not be empty")
        return cleaned


def load_environment_manifest(path: Path) -> EnvironmentTaskManifest:
    """Load a JSON or YAML environment task manifest from disk."""
    payload = _load_mapping(path)
    return EnvironmentTaskManifest.model_validate(payload)


def _load_mapping(path: Path) -> dict[str, Any]:
    source = path.expanduser()
    if not source.is_file():
        raise FileNotFoundError(str(source))
    text = source.read_text(encoding="utf-8")
    if source.suffix.lower() == ".json":
        payload = json.loads(text)
    else:
        payload = yaml.safe_load(text)
    if not isinstance(payload, dict):
        raise ValueError("environment task manifest must be a mapping")
    return payload


__all__ = ["EnvironmentTaskManifest", "load_environment_manifest"]
