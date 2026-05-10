"""SchemaVersionRegistry — knows supported snapshot schema versions,
validates snapshots against their declared contract, and upcasts old
snapshots to a newer schema version via the upcaster chain.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from brain.contracts.paths import snapshot_contracts_dir
from brain.sdk.compat.upcasters import UPCASTERS
from brain.sdk.errors import SBSchemaError, SBVersionError


class SchemaVersionRegistry:
    """Central registry for snapshot schema versions.

    Usage::

        reg = SchemaVersionRegistry()
        errors = reg.validate(snap)          # [] on success
        new_snap = reg.upcast(old_json)       # dict at latest version
    """

    SUPPORTED_VERSIONS: tuple[str, ...] = ("v1", "v2")
    CURRENT_VERSION: str = "v1"
    CONTRACTS_DIR: Path = snapshot_contracts_dir()

    # ------------------------------------------------------------------
    # Version queries
    # ------------------------------------------------------------------

    def current(self) -> str:
        """Return the current (latest) schema version string."""
        return self.CURRENT_VERSION

    def supported(self) -> tuple[str, ...]:
        """Return all supported versions."""
        return self.SUPPORTED_VERSIONS

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def validate(self, snapshot: Any) -> list[str]:
        """Validate *snapshot* against its declared ``schema_version``.

        Accepts a ``Snapshot`` model instance, a dict, or a JSON string.
        Returns a list of error strings (empty on success).

        Falls back gracefully if ``jsonschema`` is not installed — returns
        a single informational message rather than crashing.
        """
        data = self._coerce_to_dict(snapshot)
        version = data.get("meta", {}).get("schema_version", self.CURRENT_VERSION)

        schema_path = self.CONTRACTS_DIR / version / "snapshot.schema.json"
        if not schema_path.is_file():
            return [f"Schema contract not found for version {version!r} at {schema_path}"]

        try:
            import jsonschema  # type: ignore[import-untyped]
        except ImportError:
            return ["jsonschema not installed — skipping validation (pip install jsonschema)"]

        schema = json.loads(schema_path.read_text())
        errors: list[str] = []
        validator = jsonschema.Draft7Validator(schema)
        for err in validator.iter_errors(data):
            errors.append(f"{err.json_path}: {err.message}")
        return errors

    # ------------------------------------------------------------------
    # Upcasting
    # ------------------------------------------------------------------

    def upcast(self, snapshot: str | dict, *, to_version: str = "latest") -> dict:
        """Upcast an old snapshot to a newer schema version.

        Args:
            snapshot: Snapshot as JSON string or dict.
            to_version: Target version string, or ``"latest"`` for current.

        Returns:
            Dict representation of the snapshot at ``to_version``.

        Raises:
            SBVersionError: If ``from_version`` is not in SUPPORTED_VERSIONS
                or if no upcaster chain exists between the two versions.
        """
        target = self.CURRENT_VERSION if to_version == "latest" else to_version
        data = self._coerce_to_dict(snapshot)
        from_version = data.get("meta", {}).get("schema_version", self.CURRENT_VERSION)

        if from_version == target:
            return data

        if from_version not in self.SUPPORTED_VERSIONS:
            raise SBVersionError(
                f"Snapshot schema_version {from_version!r} is not supported.",
                hint=f"Supported versions: {', '.join(self.SUPPORTED_VERSIONS)}",
            )

        chain = self._build_chain(from_version, target)
        if not chain:
            raise SBVersionError(
                f"No upcaster chain from {from_version!r} to {target!r}.",
                hint="This version transition has not been implemented yet.",
            )

        result = data
        for fn in chain:
            result = fn(result)
        return result

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _coerce_to_dict(self, snapshot: Any) -> dict:
        if isinstance(snapshot, str):
            try:
                return json.loads(snapshot)
            except json.JSONDecodeError as exc:
                raise SBSchemaError(f"Invalid JSON: {exc}") from exc
        if isinstance(snapshot, dict):
            return snapshot
        # Pydantic model
        if hasattr(snapshot, "model_dump"):
            return snapshot.model_dump(mode="json")
        raise SBSchemaError(
            f"Cannot coerce type {type(snapshot).__name__} to dict.",
            hint="Pass a Snapshot instance, dict, or JSON string.",
        )

    def _build_chain(self, from_version: str, to_version: str) -> list[Callable[[dict], dict]]:
        """Return ordered list of upcaster functions for the version path."""
        # BFS over the UPCASTERS graph
        from collections import deque

        queue: deque[tuple[str, list[Callable]]] = deque([(from_version, [])])
        visited: set[str] = {from_version}

        while queue:
            current, path = queue.popleft()
            if current == to_version:
                return path
            for (src, tgt), fn in UPCASTERS.items():
                if src == current and tgt not in visited:
                    visited.add(tgt)
                    queue.append((tgt, path + [fn]))

        return []
