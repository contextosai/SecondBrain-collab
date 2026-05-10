"""Capability catalog — tracks implemented/planned features for parity auditing."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path

import yaml

from brain.contracts.paths import parity_catalog_path


class CapabilityStatus(str, Enum):
    IMPLEMENTED = "implemented"
    PLANNED = "planned"
    STUB = "stub"
    DEPRECATED = "deprecated"


@dataclass
class CapabilityEntry:
    name: str
    category: str
    status: CapabilityStatus
    description: str = ""
    source_hint: str = ""
    added: str = ""

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "category": self.category,
            "status": self.status.value,
            "description": self.description,
            "source_hint": self.source_hint,
            "added": self.added,
        }

    @classmethod
    def from_dict(cls, d: dict) -> CapabilityEntry:
        return cls(
            name=d["name"],
            category=d["category"],
            status=CapabilityStatus(d.get("status", "implemented")),
            description=d.get("description", ""),
            source_hint=d.get("source_hint", ""),
            added=d.get("added", ""),
        )


class CapabilityCatalog:
    """In-memory catalog of capability entries."""

    def __init__(self, entries: list[CapabilityEntry] | None = None) -> None:
        self._entries: list[CapabilityEntry] = list(entries or [])

    def add(self, entry: CapabilityEntry) -> None:
        self._entries.append(entry)

    @property
    def entries(self) -> list[CapabilityEntry]:
        return list(self._entries)

    def by_status(self, status: CapabilityStatus) -> list[CapabilityEntry]:
        return [e for e in self._entries if e.status == status]

    def by_category(self, category: str) -> list[CapabilityEntry]:
        return [e for e in self._entries if e.category == category]

    def coverage_ratio(self) -> float:
        if not self._entries:
            return 0.0
        implemented = sum(1 for e in self._entries if e.status == CapabilityStatus.IMPLEMENTED)
        return implemented / len(self._entries)

    def to_dict(self) -> dict:
        return {"entries": [e.to_dict() for e in self._entries]}


def _default_catalog_path() -> Path:
    """contracts/parity_catalog.yaml relative to repo root."""
    return parity_catalog_path()


def load_catalog(path: Path | None = None) -> CapabilityCatalog:
    """Load from YAML. Returns empty catalog if file missing."""
    target = path or _default_catalog_path()
    if not target.exists():
        return CapabilityCatalog()
    with open(target) as f:
        data = yaml.safe_load(f) or {}
    entries = [CapabilityEntry.from_dict(d) for d in data.get("entries", [])]
    return CapabilityCatalog(entries)


def save_catalog(catalog: CapabilityCatalog, path: Path | None = None) -> None:
    """Save to YAML."""
    target = path or _default_catalog_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w") as f:
        yaml.dump(catalog.to_dict(), f, default_flow_style=False, sort_keys=False)
