"""AgentRegistry — SQLite-backed CRUD + intent-based discovery.

Tables (migration 025):
  agent_manifests, agent_prompt_packs, agent_capabilities,
  agent_tools, agent_subagents
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain.db.migrator import run_migrations
from brain.db.topology import StateDatabase, domain_migrations_dir, resolve_db_path
from brain.state.db import get_connection

from .models import AgentManifest, PromptPackManifest
from .validation import validate_agent_registration


@dataclass
class AgentRegistry:
    """Queryable, SQLite-backed registry for AgentManifest records."""

    db_path: Path

    def __post_init__(self) -> None:
        self.db_path = resolve_db_path(self.db_path, StateDatabase.WORK)
        run_migrations(
            self.db_path,
            migrations_dir=domain_migrations_dir(StateDatabase.WORK),
        )

    # ------------------------------------------------------------------
    # Write operations
    # ------------------------------------------------------------------

    def register_agent(
        self,
        manifest: AgentManifest,
        prompt_pack: PromptPackManifest | None = None,
    ) -> None:
        """Upsert a manifest (and optional prompt pack) into the registry."""
        validate_agent_registration(
            manifest,
            prompt_pack,
            registry=self,
        ).raise_for_errors()
        now = datetime.now(timezone.utc).isoformat()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO agent_manifests
                    (id, slug, name, version, description, author,
                     entrypoint, manifest_json, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    slug=excluded.slug,
                    name=excluded.name,
                    version=excluded.version,
                    description=excluded.description,
                    author=excluded.author,
                    entrypoint=excluded.entrypoint,
                    manifest_json=excluded.manifest_json,
                    updated_at=excluded.updated_at
                """,
                (
                    manifest.id,
                    manifest.slug,
                    manifest.name,
                    manifest.version,
                    manifest.description,
                    manifest.author,
                    manifest.entrypoint,
                    manifest.model_dump_json(),
                    manifest.created_at,
                    now,
                ),
            )

            # Replace capabilities
            conn.execute("DELETE FROM agent_capabilities WHERE agent_id = ?", (manifest.id,))
            for intent in manifest.capabilities.intents:
                conn.execute(
                    "INSERT OR IGNORE INTO agent_capabilities (agent_id, kind, value) "
                    "VALUES (?, 'intent', ?)",
                    (manifest.id, intent),
                )
            for tag in manifest.capabilities.tags:
                conn.execute(
                    "INSERT OR IGNORE INTO agent_capabilities (agent_id, kind, value) "
                    "VALUES (?, 'tag', ?)",
                    (manifest.id, tag),
                )
            for domain in manifest.capabilities.domains:
                conn.execute(
                    "INSERT OR IGNORE INTO agent_capabilities (agent_id, kind, value) "
                    "VALUES (?, 'domain', ?)",
                    (manifest.id, domain),
                )
            for pattern in manifest.capabilities.patterns:
                conn.execute(
                    "INSERT OR IGNORE INTO agent_capabilities (agent_id, kind, value) "
                    "VALUES (?, 'pattern', ?)",
                    (manifest.id, pattern),
                )
            for modality in manifest.capabilities.modalities:
                conn.execute(
                    "INSERT OR IGNORE INTO agent_capabilities (agent_id, kind, value) "
                    "VALUES (?, 'modality', ?)",
                    (manifest.id, modality),
                )
            if manifest.capabilities.safety_profile:
                conn.execute(
                    "INSERT OR IGNORE INTO agent_capabilities (agent_id, kind, value) "
                    "VALUES (?, 'safety_profile', ?)",
                    (manifest.id, manifest.capabilities.safety_profile),
                )

            # Replace tools
            conn.execute("DELETE FROM agent_tools WHERE agent_id = ?", (manifest.id,))
            for mcp in manifest.tools.mcp_servers:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO agent_tools
                        (agent_id, kind, server_name, tool_name, details_json)
                    VALUES (?, 'mcp_server', ?, NULL, ?)
                    """,
                    (manifest.id, mcp.server_name, mcp.model_dump_json()),
                )
            for tool_name in manifest.tools.tool_allowlist:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO agent_tools
                        (agent_id, kind, server_name, tool_name, details_json)
                    VALUES (?, 'local_tool', NULL, ?, NULL)
                    """,
                    (manifest.id, tool_name),
                )

            # Replace subagent edges
            conn.execute(
                "DELETE FROM agent_subagents WHERE parent_agent_id = ?",
                (manifest.id,),
            )
            for child in manifest.subagents.children:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO agent_subagents
                        (parent_agent_id, child_agent_id, role, when_to_call)
                    VALUES (?, ?, ?, ?)
                    """,
                    (manifest.id, child.agent_id, child.role, child.when_to_call),
                )

            # Upsert prompt pack
            if prompt_pack is not None:
                conn.execute(
                    """
                    INSERT INTO agent_prompt_packs
                        (pack_id, agent_id, version, pack_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(pack_id) DO UPDATE SET
                        version=excluded.version,
                        pack_json=excluded.pack_json,
                        updated_at=excluded.updated_at
                    """,
                    (
                        prompt_pack.pack_id,
                        prompt_pack.agent_id,
                        prompt_pack.version,
                        prompt_pack.model_dump_json(),
                        prompt_pack.created_at,
                        now,
                    ),
                )

    def update_agent(
        self,
        manifest: AgentManifest,
        prompt_pack: PromptPackManifest | None = None,
    ) -> None:
        """Alias for register_agent (upsert semantics)."""
        self.register_agent(manifest, prompt_pack)

    def set_status(self, agent_id: str, status: str) -> None:
        """Set agent status: active | requires_setup | archived."""
        now = datetime.now(timezone.utc).isoformat()
        with get_connection(self.db_path) as conn:
            conn.execute(
                "UPDATE agent_manifests SET status=?, updated_at=? WHERE id=?",
                (status, now, agent_id),
            )

    # ------------------------------------------------------------------
    # Read operations
    # ------------------------------------------------------------------

    def get_agent(self, agent_id_or_slug: str) -> AgentManifest | None:
        """Retrieve by id or slug (case-sensitive)."""
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT manifest_json FROM agent_manifests WHERE id = ? OR slug = ? LIMIT 1",
                (agent_id_or_slug, agent_id_or_slug),
            ).fetchone()
            if not row:
                return None
            return AgentManifest.model_validate_json(row["manifest_json"])

    def list_agents(
        self,
        *,
        tags: list[str] | None = None,
        intents: list[str] | None = None,
        domains: list[str] | None = None,
        patterns: list[str] | None = None,
        modalities: list[str] | None = None,
        safety_profiles: list[str] | None = None,
        status: str = "active",
    ) -> list[AgentManifest]:
        """List agents with optional capability filters."""
        parts: list[str] = ["SELECT DISTINCT m.manifest_json FROM agent_manifests m"]
        params: list[Any] = []
        where: list[str] = []

        if status:
            where.append("m.status = ?")
            params.append(status)

        if tags or intents:
            parts.append("LEFT JOIN agent_capabilities c ON c.agent_id = m.id")
            conditions: list[str] = []
            if tags:
                ph = ",".join("?" * len(tags))
                conditions.append(f"(c.kind = 'tag' AND c.value IN ({ph}))")
                params.extend(tags)
            if intents:
                ph = ",".join("?" * len(intents))
                conditions.append(f"(c.kind = 'intent' AND c.value IN ({ph}))")
                params.extend(intents)
            where.append(f"({' OR '.join(conditions)})")

        query = " ".join(parts)
        if where:
            query += " WHERE " + " AND ".join(where)
        query += " ORDER BY m.name ASC"

        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(query, params).fetchall()
            agents = [AgentManifest.model_validate_json(r["manifest_json"]) for r in rows]

        if status == "active":
            agents = [agent for agent in agents if not agent.revoked]

        return [
            agent
            for agent in agents
            if _matches_all_capability_filters(
                agent,
                domains=domains,
                patterns=patterns,
                modalities=modalities,
                safety_profiles=safety_profiles,
            )
        ]

    def resolve_by_intent(self, intent: str) -> list[AgentManifest]:
        """Return active agents that support *intent*, ranked by exactness."""
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT DISTINCT m.manifest_json,
                       CASE WHEN c.value = ? THEN 0 ELSE 1 END AS rank
                FROM agent_manifests m
                JOIN agent_capabilities c ON c.agent_id = m.id
                WHERE c.kind = 'intent'
                  AND (c.value = ? OR c.value LIKE ?)
                  AND m.status = 'active'
                ORDER BY rank, m.name
                """,
                (intent, intent, f"%{intent}%"),
            ).fetchall()
            return [
                agent
                for agent in (AgentManifest.model_validate_json(r["manifest_json"]) for r in rows)
                if not agent.revoked
            ]

    def get_prompt_pack(self, pack_id: str) -> PromptPackManifest | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT pack_json FROM agent_prompt_packs WHERE pack_id = ? LIMIT 1",
                (pack_id,),
            ).fetchone()
            if not row:
                return None
            return PromptPackManifest.model_validate_json(row["pack_json"])

    def get_prompt_pack_for_agent(self, agent_id: str) -> PromptPackManifest | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT pack_json FROM agent_prompt_packs WHERE agent_id = ? LIMIT 1",
                (agent_id,),
            ).fetchone()
            if not row:
                return None
            return PromptPackManifest.model_validate_json(row["pack_json"])

    # ------------------------------------------------------------------
    # Integrity
    # ------------------------------------------------------------------

    def validate_registry_integrity(self) -> list[str]:
        """Check for orphaned records. Returns list of issue strings."""
        issues: list[str] = []
        with get_connection(self.db_path) as conn:
            conn.row_factory = None
            for row in conn.execute(
                "SELECT pack_id FROM agent_prompt_packs "
                "WHERE agent_id NOT IN (SELECT id FROM agent_manifests)"
            ).fetchall():
                issues.append(f"Orphaned prompt pack: {row[0]}")
            for row in conn.execute(
                "SELECT DISTINCT agent_id FROM agent_capabilities "
                "WHERE agent_id NOT IN (SELECT id FROM agent_manifests)"
            ).fetchall():
                issues.append(f"Orphaned capability for agent_id: {row[0]}")
            for row in conn.execute(
                "SELECT DISTINCT agent_id FROM agent_tools "
                "WHERE agent_id NOT IN (SELECT id FROM agent_manifests)"
            ).fetchall():
                issues.append(f"Orphaned tool record for agent_id: {row[0]}")
            for row in conn.execute(
                "SELECT DISTINCT child_agent_id FROM agent_subagents "
                "WHERE child_agent_id NOT IN (SELECT id FROM agent_manifests)"
            ).fetchall():
                issues.append(f"Missing subagent manifest for child_agent_id: {row[0]}")
        return issues

    # ------------------------------------------------------------------
    # Convenience factory
    # ------------------------------------------------------------------

    @classmethod
    def from_settings(cls, settings: Any) -> "AgentRegistry":
        return cls(db_path=settings.paths.db_path)


def _matches_all_capability_filters(
    manifest: AgentManifest,
    *,
    domains: list[str] | None,
    patterns: list[str] | None,
    modalities: list[str] | None,
    safety_profiles: list[str] | None,
) -> bool:
    return (
        _matches_any(manifest.capabilities.domains, domains)
        and _matches_any(manifest.capabilities.patterns, patterns)
        and _matches_any(manifest.capabilities.modalities, modalities)
        and _matches_any(
            [manifest.capabilities.safety_profile] if manifest.capabilities.safety_profile else [],
            safety_profiles,
        )
    )


def _matches_any(values: list[str], requested: list[str] | None) -> bool:
    if not requested:
        return True
    return bool(set(values) & set(requested))
