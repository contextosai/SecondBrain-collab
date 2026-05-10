"""In-memory skill manifest registry with optional SQLite persistence."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from brain.skills.loader import scan_skill_roots, skill_bundle_mtime
from brain.skills.models import SkillManifest
from brain.db.migrator import run_migrations
from brain.db.topology import StateDatabase, domain_migrations_dir, resolve_db_path


class SkillRegistry:
    """Caches discovered skill manifests keyed by (path, mtime, content_hash).

    Optionally persists metadata to an SQLite ``skill_registry`` table
    when a *db_path* is provided.
    """

    def __init__(self, *, db_path: Path | None = None) -> None:
        self._manifests: dict[str, SkillManifest] = {}
        self._db_path = (
            resolve_db_path(db_path, StateDatabase.WORK) if db_path is not None else None
        )
        if self._db_path is not None:
            run_migrations(
                self._db_path,
                migrations_dir=domain_migrations_dir(StateDatabase.WORK),
            )

    @property
    def manifests(self) -> dict[str, SkillManifest]:
        return dict(self._manifests)

    def refresh(self, roots: list[Path]) -> list[SkillManifest]:
        """Re-scan roots and update the in-memory cache (+ optional DB)."""
        new_manifests = scan_skill_roots(roots)
        self._manifests = {m.name: m for m in new_manifests}
        if self._db_path is not None:
            self._persist(new_manifests)
        return new_manifests

    def get(self, name: str) -> SkillManifest | None:
        return self._manifests.get(name)

    def all_manifests(self) -> list[SkillManifest]:
        return list(self._manifests.values())

    def names(self) -> list[str]:
        return list(self._manifests.keys())

    def is_stale(self, manifest: SkillManifest) -> bool:
        """Check whether a cached manifest is outdated vs disk."""
        skill_md = manifest.path / "SKILL.md"
        if not skill_md.exists():
            return True
        current_mtime = skill_bundle_mtime(manifest.path)
        return current_mtime != manifest.mtime

    # ------------------------------------------------------------------
    # SQLite persistence helpers
    # ------------------------------------------------------------------

    def _persist(self, manifests: list[SkillManifest]) -> None:
        if self._db_path is None:
            return
        try:
            conn = sqlite3.connect(str(self._db_path))
            conn.execute("PRAGMA journal_mode=WAL")
            for m in manifests:
                conn.execute(
                    """INSERT OR REPLACE INTO skill_registry
                       (name, description, version, content_hash, path,
                        trust_level, safety_class, required_tools_json,
                        examples_json, tests_json, performance_json,
                        metadata_json, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))""",
                    (
                        m.name,
                        m.description,
                        m.frontmatter.version,
                        m.content_hash,
                        str(m.path),
                        m.frontmatter.trust_level,
                        m.frontmatter.safety_class,
                        json.dumps(m.required_tools, ensure_ascii=True),
                        json.dumps(m.frontmatter.examples, ensure_ascii=True),
                        json.dumps(m.frontmatter.tests, ensure_ascii=True),
                        json.dumps(m.frontmatter.performance, ensure_ascii=True),
                        json.dumps(m.frontmatter.metadata, ensure_ascii=True),
                    ),
                )
            conn.commit()
            conn.close()
        except Exception:
            pass

    def load_from_db(self) -> list[dict[str, Any]]:
        """Load persisted rows from the DB (informational, not used for routing)."""
        if self._db_path is None:
            return []
        try:
            conn = sqlite3.connect(str(self._db_path))
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT * FROM skill_registry ORDER BY name").fetchall()
            conn.close()
            return [dict(r) for r in rows]
        except Exception:
            return []

    def snapshot_payload(self) -> dict[str, Any]:
        """Export the current in-memory manifest set as a JSON-friendly payload."""
        rows = []
        for manifest in self.all_manifests():
            rows.append(
                {
                    "name": manifest.name,
                    "description": manifest.description,
                    "version": manifest.frontmatter.version,
                    "path": str(manifest.path),
                    "content_hash": manifest.content_hash,
                    "triggers": list(manifest.frontmatter.triggers),
                    "allowed_tools": list(manifest.frontmatter.allowed_tools),
                    "required_tools": list(manifest.required_tools),
                    "trust_level": manifest.trust_level,
                    "safety_class": manifest.safety_class,
                    "examples": list(manifest.frontmatter.examples),
                    "tests": list(manifest.frontmatter.tests),
                    "performance": dict(manifest.frontmatter.performance),
                    "metadata": dict(manifest.frontmatter.metadata),
                }
            )
        return {"count": len(rows), "skills": rows}
