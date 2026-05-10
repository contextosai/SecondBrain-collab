"""Feature list — JSON ground-truth for project-mode coding agents.

Stored as JSON (not Markdown) on purpose: rigid structure resists casual edits
by the model and makes the passes-flag the single source of truth for "is this
done?". An agent updates `passes: true` only after verifying a feature works
end-to-end.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


SCHEMA_VERSION = 1


@dataclass
class Feature:
    """A single user-visible behaviour the project must support."""

    id: str
    description: str
    category: str = "functional"
    steps: list[str] = field(default_factory=list)
    passes: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Feature":
        return cls(
            id=str(data.get("id") or f"feat_{uuid.uuid4().hex[:8]}"),
            description=str(data.get("description", "")),
            category=str(data.get("category", "functional")),
            steps=[str(s) for s in (data.get("steps") or [])],
            passes=bool(data.get("passes", False)),
        )


class FeatureStore:
    """Load/save/update operations for a `.sb/features.json` file."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    # ------------------------------------------------------------------ #
    # Load / save
    # ------------------------------------------------------------------ #

    def exists(self) -> bool:
        return self.path.exists()

    def load(self) -> list[Feature]:
        if not self.exists():
            return []
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return []
        items = payload.get("features", []) if isinstance(payload, dict) else payload
        return [Feature.from_dict(it) for it in items if isinstance(it, dict)]

    def save(self, features: list[Feature]) -> None:
        payload = {
            "schema_version": SCHEMA_VERSION,
            "features": [f.to_dict() for f in features],
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    # ------------------------------------------------------------------ #
    # Mutations
    # ------------------------------------------------------------------ #

    def add(self, feature: Feature) -> None:
        existing = self.load()
        existing.append(feature)
        self.save(existing)

    def update_passes(self, feature_id: str, *, passes: bool) -> bool:
        """Set `passes` on the feature with *feature_id*. Returns True if it existed."""
        existing = self.load()
        found = False
        for f in existing:
            if f.id == feature_id:
                f.passes = passes
                found = True
                break
        if found:
            self.save(existing)
        return found

    # ------------------------------------------------------------------ #
    # Queries
    # ------------------------------------------------------------------ #

    def next_incomplete(self) -> Feature | None:
        for f in self.load():
            if not f.passes:
                return f
        return None

    def summary(self) -> dict[str, int]:
        items = self.load()
        passed = sum(1 for f in items if f.passes)
        return {"total": len(items), "passed": passed, "remaining": len(items) - passed}
