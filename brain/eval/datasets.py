"""Versioned, append-only dataset store backed by JSONL files.

Layout on disk:
    {root}/
        {name}_v1.jsonl     ← version 1
        {name}_v2.jsonl     ← version 2
        ...

Each line in a JSONL file is a DatasetExample serialised as JSON.
Version numbers are auto-incremented: creating a dataset whose name
already exists produces the next version rather than overwriting.

Typical usage:

    from brain.eval.datasets import Dataset, DatasetExample, default_datasets_dir

    examples = [
        DatasetExample(
            input={"query": "What is Project Alpha?"},
            output={"expected": "Project Alpha is an API redesign initiative."},
            metadata={"domain": "projects", "difficulty": "easy"},
        )
    ]
    ds = Dataset.create("qa-baseline", examples)
    # → saved to vault/.datasets/qa-baseline_v1.jsonl

    ds2 = Dataset.load_latest("qa-baseline")
    for ex in ds2.examples:
        print(ex.input["query"])
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


# ---------------------------------------------------------------------------
# Default storage location
# ---------------------------------------------------------------------------


def default_datasets_dir() -> Path:
    """Return vault/.datasets/, creating it if absent."""
    try:
        from brain.config import get_settings

        root = get_settings().paths.vault / ".datasets"
    except Exception:
        root = Path.cwd() / "vault" / ".datasets"
    root.mkdir(parents=True, exist_ok=True)
    return root


# ---------------------------------------------------------------------------
# DatasetExample
# ---------------------------------------------------------------------------


@dataclass
class DatasetExample:
    """One row in a dataset.

    Attributes:
        input:    Fields fed to the task function (e.g. ``{"query": "..."}``)
        output:   Reference / expected output (e.g. ``{"expected": "..."}``)
        metadata: Arbitrary context — domain, difficulty, source, split, etc.
    """

    input: dict[str, Any]
    output: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "DatasetExample":
        return cls(
            input=d.get("input", {}),
            output=d.get("output", {}),
            metadata=d.get("metadata", {}),
        )


# ---------------------------------------------------------------------------
# Dataset
# ---------------------------------------------------------------------------


@dataclass
class Dataset:
    """An immutable, versioned collection of DatasetExamples.

    Don't construct directly — use ``Dataset.create()`` or ``Dataset.load()``.
    """

    name: str
    version: int
    created_at: str
    description: str
    examples: list[DatasetExample]

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def jsonl_path(self, root: Path | None = None) -> Path:
        r = root or default_datasets_dir()
        return r / f"{self.name}_v{self.version}.jsonl"

    def save(self, root: Path | None = None) -> Path:
        """Write examples to JSONL and return the file path."""
        path = self.jsonl_path(root)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as fh:
            # First line: dataset header (prefixed with "#!" so loaders can detect it)
            header = {
                "__header__": True,
                "name": self.name,
                "version": self.version,
                "created_at": self.created_at,
                "description": self.description,
                "example_count": len(self.examples),
            }
            fh.write(json.dumps(header, ensure_ascii=False) + "\n")
            for ex in self.examples:
                fh.write(json.dumps(ex.to_dict(), ensure_ascii=False) + "\n")
        return path

    # ------------------------------------------------------------------
    # Factories
    # ------------------------------------------------------------------

    @classmethod
    def create(
        cls,
        name: str,
        examples: list[DatasetExample],
        *,
        description: str = "",
        root: Path | None = None,
    ) -> "Dataset":
        """Create a new version of *name*, auto-incrementing the version number."""
        _validate_name(name)
        r = root or default_datasets_dir()
        version = _next_version(name, r)
        ds = cls(
            name=name,
            version=version,
            created_at=datetime.now(timezone.utc).isoformat(),
            description=description,
            examples=list(examples),
        )
        ds.save(r)
        return ds

    @classmethod
    def load(cls, name: str, version: int, root: Path | None = None) -> "Dataset":
        """Load a specific version of a dataset."""
        r = root or default_datasets_dir()
        path = r / f"{name}_v{version}.jsonl"
        if not path.exists():
            raise FileNotFoundError(f"Dataset not found: {path}")
        return cls._load_from_path(path)

    @classmethod
    def load_latest(cls, name: str, root: Path | None = None) -> "Dataset":
        """Load the highest-numbered version of *name*."""
        r = root or default_datasets_dir()
        versions = _existing_versions(name, r)
        if not versions:
            raise FileNotFoundError(f"No dataset named '{name}' in {r}")
        return cls.load(name, max(versions), r)

    @classmethod
    def _load_from_path(cls, path: Path) -> "Dataset":
        lines = path.read_text(encoding="utf-8").splitlines()
        if not lines:
            raise ValueError(f"Dataset file is empty: {path}")

        examples: list[DatasetExample] = []
        header: dict[str, Any] = {}

        for line in lines:
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            if obj.get("__header__"):
                header = obj
            else:
                examples.append(DatasetExample.from_dict(obj))

        # Fall back to parsing name/version from filename if header missing
        stem = path.stem  # e.g. "qa-baseline_v1"
        m = re.match(r"^(.+)_v(\d+)$", stem)
        name = header.get("name") or (m.group(1) if m else stem)
        version = header.get("version") or (int(m.group(2)) if m else 1)

        return cls(
            name=name,
            version=version,
            created_at=header.get("created_at", ""),
            description=header.get("description", ""),
            examples=examples,
        )

    # ------------------------------------------------------------------
    # Convenience
    # ------------------------------------------------------------------

    def __len__(self) -> int:
        return len(self.examples)

    def __repr__(self) -> str:
        return f"Dataset(name={self.name!r}, version={self.version}, examples={len(self.examples)})"


# ---------------------------------------------------------------------------
# Registry helpers
# ---------------------------------------------------------------------------


def list_datasets(root: Path | None = None) -> list[dict[str, Any]]:
    """Return summary dicts for every dataset version found in *root*."""
    r = root or default_datasets_dir()
    if not r.exists():
        return []
    results: list[dict[str, Any]] = []
    for path in sorted(r.glob("*_v*.jsonl")):
        m = re.match(r"^(.+)_v(\d+)$", path.stem)
        if not m:
            continue
        name, version = m.group(1), int(m.group(2))
        # Peek at the header line for metadata
        try:
            first_line = path.read_text(encoding="utf-8").splitlines()[0]
            hdr = json.loads(first_line)
            count = hdr.get("example_count", "?")
            created = hdr.get("created_at", "")
            description = hdr.get("description", "")
        except Exception:
            count, created, description = "?", "", ""
        results.append(
            {
                "name": name,
                "version": version,
                "example_count": count,
                "created_at": created,
                "description": description,
                "path": str(path),
            }
        )
    return results


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _validate_name(name: str) -> None:
    if not re.match(r"^[a-zA-Z0-9_\-]+$", name):
        raise ValueError(
            f"Dataset name must be alphanumeric with hyphens/underscores, got: {name!r}"
        )


def _existing_versions(name: str, root: Path) -> list[int]:
    versions = []
    for path in root.glob(f"{name}_v*.jsonl"):
        m = re.match(rf"^{re.escape(name)}_v(\d+)$", path.stem)
        if m:
            versions.append(int(m.group(1)))
    return versions


def _next_version(name: str, root: Path) -> int:
    existing = _existing_versions(name, root)
    return max(existing) + 1 if existing else 1
