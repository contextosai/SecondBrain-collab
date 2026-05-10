"""DecisionResolver — load and look up DecisionSpec documents.

Specs are stored as JSON files in a directory (typically contracts/decision_specs/).
The resolver loads them on init and provides resolution by decision_id.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from .spec import DecisionSpec

logger = logging.getLogger(__name__)


class DecisionResolver:
    """Resolve decision IDs to DecisionSpec instances.

    Specs are loaded from JSON files in *specs_dir* on construction.
    Additional specs can be registered at runtime via register().
    """

    def __init__(self, specs_dir: Path | None = None):
        self._specs: dict[str, DecisionSpec] = {}
        if specs_dir and specs_dir.is_dir():
            self._load_directory(specs_dir)

    def resolve(self, decision_id: str) -> DecisionSpec | None:
        """Look up a DecisionSpec by its decision_id. Returns None if not found."""
        return self._specs.get(decision_id)

    def register(self, spec: DecisionSpec) -> None:
        """Register a DecisionSpec at runtime (e.g. from code or DB)."""
        self._specs[spec.decision_id] = spec
        logger.debug("Registered DecisionSpec: %s", spec.decision_id)

    def list_ids(self) -> list[str]:
        """Return all registered decision IDs."""
        return sorted(self._specs.keys())

    def _load_directory(self, specs_dir: Path) -> None:
        """Load all *.json files from specs_dir as DecisionSpec documents."""
        for path in sorted(specs_dir.glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                spec = DecisionSpec.model_validate(raw)
                self._specs[spec.decision_id] = spec
                logger.debug("Loaded DecisionSpec from %s: %s", path, spec.decision_id)
            except Exception as exc:
                logger.warning("Failed to load DecisionSpec from %s: %s", path, exc)

    @classmethod
    def from_spec_list(cls, specs: list[DecisionSpec]) -> DecisionResolver:
        """Create a resolver pre-loaded with a list of specs."""
        resolver = cls()
        for spec in specs:
            resolver.register(spec)
        return resolver
