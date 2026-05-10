"""Version manager — auto-incrementing semver plus persistent lineage.

Versions are monotonically increasing semver strings of the form ``vA.B.C``
scoped *per resource*. The bump rule is simple and deterministic:

* ``update`` with structural change to impl/schema → minor bump (A.B+1.0)
* ``update`` with metadata/param-only change           → patch bump (A.B.C+1)
* ``restore`` a historical version → new version that references the old
  content (never destructive; the old record stays in the lineage).

All records are persisted to a single table ``agp_resource_records`` keyed
by ``(type, name, version)``. The parent→child edge is carried inline on
the ``ResourceRecord.parent_version`` field, so the lineage forms a DAG
that we can walk in either direction.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from typing import Iterator

from .entity import EntityType, ResourceRecord

log = logging.getLogger(__name__)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS agp_resource_records (
    type            TEXT    NOT NULL,
    name            TEXT    NOT NULL,
    version         TEXT    NOT NULL,
    parent_version  TEXT,
    record_json     TEXT    NOT NULL,
    created_at      REAL    NOT NULL,
    PRIMARY KEY (type, name, version)
);

CREATE INDEX IF NOT EXISTS ix_agp_resource_records_name
    ON agp_resource_records (type, name, created_at);
"""


class VersionManager:
    """Monotonic version lineage + SQLite persistence."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = str(db_path)
        self._lock = RLock()
        self._ensure_schema()

    # ------------------------------------------------------------------
    # Schema
    # ------------------------------------------------------------------

    def _ensure_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(_SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self._db_path)
        try:
            conn.row_factory = sqlite3.Row
            yield conn
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Core ops
    # ------------------------------------------------------------------

    def next_version(
        self,
        type_: EntityType,
        name: str,
        *,
        kind: str = "minor",
    ) -> str:
        """Return the next semver string for the given resource.

        ``kind`` ∈ {"major", "minor", "patch"}.
        """
        with self._lock:
            current = self._latest_version(type_, name)
            if current is None:
                return "v1.0.0"
            return _bump(current, kind)

    def record(self, type_: EntityType, name: str, version: str) -> ResourceRecord | None:
        """Fetch a specific version."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT record_json FROM agp_resource_records "
                "WHERE type = ? AND name = ? AND version = ?",
                (type_.value, name, version),
            ).fetchone()
        if row is None:
            return None
        return ResourceRecord.from_dict(json.loads(row["record_json"]))

    def latest(self, type_: EntityType, name: str) -> ResourceRecord | None:
        """Return the most recently created record for the resource."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT record_json FROM agp_resource_records "
                "WHERE type = ? AND name = ? "
                "ORDER BY created_at DESC, version DESC LIMIT 1",
                (type_.value, name),
            ).fetchone()
        if row is None:
            return None
        return ResourceRecord.from_dict(json.loads(row["record_json"]))

    def lineage(self, type_: EntityType, name: str) -> list[ResourceRecord]:
        """All versions for a resource, oldest → newest."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT record_json FROM agp_resource_records "
                "WHERE type = ? AND name = ? "
                "ORDER BY created_at ASC, version ASC",
                (type_.value, name),
            ).fetchall()
        return [ResourceRecord.from_dict(json.loads(r["record_json"])) for r in rows]

    def all_names(self, type_: EntityType) -> list[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT name FROM agp_resource_records WHERE type = ? ORDER BY name",
                (type_.value,),
            ).fetchall()
        return [r["name"] for r in rows]

    def commit(self, record: ResourceRecord) -> ResourceRecord:
        """Persist a record. Idempotent on (type, name, version)."""
        if not record.created_at:
            record.created_at = time.time()
        payload = json.dumps(record.to_dict(), sort_keys=True)
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO agp_resource_records "
                "(type, name, version, parent_version, record_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    record.type.value,
                    record.name,
                    record.version,
                    record.parent_version,
                    payload,
                    record.created_at,
                ),
            )
        log.debug(
            "agp.version: committed %s/%s@%s (parent=%s)",
            record.type.value,
            record.name,
            record.version,
            record.parent_version,
        )
        return record

    def restore(
        self,
        type_: EntityType,
        name: str,
        version: str,
    ) -> ResourceRecord:
        """Additive rollback.

        Reads the old record and *re-commits* its content under a new patch
        version that points at the old version as its parent. The original
        record is never removed — lineage is preserved.
        """
        old = self.record(type_, name, version)
        if old is None:
            raise KeyError(f"no such record {type_.value}/{name}@{version}")
        new_version = self.next_version(type_, name, kind="patch")
        restored = ResourceRecord(
            entity=old.entity,
            version=new_version,
            impl_descriptor=old.impl_descriptor,
            init_params=dict(old.init_params),
            exported_schemas=dict(old.exported_schemas),
            parent_version=version,
            tags=[*old.tags, f"restored_from:{version}"],
        )
        return self.commit(restored)

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _latest_version(self, type_: EntityType, name: str) -> str | None:
        latest = self.latest(type_, name)
        return latest.version if latest else None


# ----------------------------------------------------------------------
# Semver helpers
# ----------------------------------------------------------------------


def _bump(version: str, kind: str) -> str:
    """Bump a ``vA.B.C`` string. Unknown ``kind`` falls back to patch."""
    if not version.startswith("v"):
        raise ValueError(f"expected semver starting with 'v', got {version!r}")
    core = version[1:]
    parts = core.split(".")
    if len(parts) != 3:
        raise ValueError(f"expected three-part semver, got {version!r}")
    major, minor, patch = (int(p) for p in parts)
    if kind == "major":
        major, minor, patch = major + 1, 0, 0
    elif kind == "minor":
        minor, patch = minor + 1, 0
    else:  # patch / unknown
        patch = patch + 1
    return f"v{major}.{minor}.{patch}"
