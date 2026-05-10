"""Strict loader for codified-context subsystem registry."""

from __future__ import annotations

from pathlib import Path

import yaml

from .models import ContextSubsystemRegistry, SubsystemSpec


class ContextRegistryError(ValueError):
    """Raised when codified subsystem registry is missing or invalid."""


def load_context_subsystem_registry(path: Path) -> ContextSubsystemRegistry:
    """Load and validate a subsystem registry YAML payload."""
    registry_path = Path(path)
    if not registry_path.exists():
        raise ContextRegistryError(f"Registry file not found: {registry_path}")

    try:
        raw = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ContextRegistryError(f"Invalid YAML in {registry_path}: {exc}") from exc
    except OSError as exc:
        raise ContextRegistryError(f"Unable to read registry file {registry_path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ContextRegistryError(f"Registry root must be a mapping: {registry_path}")

    try:
        model = ContextSubsystemRegistry.model_validate(raw)
    except Exception as exc:  # noqa: BLE001
        raise ContextRegistryError(f"Invalid registry schema in {registry_path}: {exc}") from exc

    model.subsystems = sorted(model.subsystems, key=lambda s: s.id)
    return model


def load_subsystems(path: Path) -> tuple[SubsystemSpec, ...]:
    """Load validated subsystem entries sorted by subsystem id."""
    return tuple(load_context_subsystem_registry(path).subsystems)
