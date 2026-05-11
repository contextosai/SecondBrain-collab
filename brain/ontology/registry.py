"""Ontology, glossary, and schema registry services."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain.db.topology import StateDatabase, resolve_db_path
from brain.state.db import get_connection


class OntologyRegistry:
    def __init__(self, db_path: Path):
        self.db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)

    def upsert_entity(
        self,
        entity_type: str,
        description: str,
        attributes: dict[str, Any] | None = None,
        *,
        version: int = 1,
        status: str = "active",
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO ontology_entities (
                    entity_type, description, attributes_json, version, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(entity_type) DO UPDATE SET
                    description=excluded.description,
                    attributes_json=excluded.attributes_json,
                    version=excluded.version,
                    status=excluded.status,
                    updated_at=excluded.updated_at
                """,  # noqa: E501
                (
                    entity_type,
                    description,
                    json.dumps(attributes or {}, ensure_ascii=True),
                    version,
                    status,
                    now,
                    now,
                ),
            )

    def upsert_relation(
        self,
        relation_type: str,
        from_entity_type: str,
        to_entity_type: str,
        description: str,
        *,
        version: int = 1,
        status: str = "active",
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO ontology_relations (
                    relation_type, from_entity_type, to_entity_type,
                    description, version, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(relation_type) DO UPDATE SET
                    from_entity_type=excluded.from_entity_type,
                    to_entity_type=excluded.to_entity_type,
                    description=excluded.description,
                    version=excluded.version,
                    status=excluded.status,
                    updated_at=excluded.updated_at
                """,
                (
                    relation_type,
                    from_entity_type,
                    to_entity_type,
                    description,
                    version,
                    status,
                    now,
                    now,
                ),
            )

    def list_entities(self) -> list[dict[str, Any]]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT * FROM ontology_entities ORDER BY entity_type").fetchall()
            return [dict(r) for r in rows]

    def get_entity(self, entity_type: str) -> dict[str, Any] | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM ontology_entities WHERE entity_type=?", (entity_type,)
            ).fetchone()
            return dict(row) if row else None

    def list_relations(self) -> list[dict[str, Any]]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM ontology_relations ORDER BY relation_type"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_relation(self, relation_type: str) -> dict[str, Any] | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM ontology_relations WHERE relation_type=?", (relation_type,)
            ).fetchone()
            return dict(row) if row else None

    def relations_for(self, entity_type: str) -> list[dict[str, Any]]:
        """Return all relations where entity_type appears as source or target."""
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """SELECT * FROM ontology_relations
                   WHERE from_entity_type=? OR to_entity_type=?
                   ORDER BY relation_type""",
                (entity_type, entity_type),
            ).fetchall()
            return [dict(r) for r in rows]


class GlossaryRegistry:
    def __init__(self, db_path: Path):
        self.db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)

    def upsert_term(
        self,
        canonical_id: str,
        term: str,
        aliases: list[str] | None = None,
        definition: str = "",
        *,
        version: int = 1,
        status: str = "active",
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO glossary_terms (
                    canonical_id, term, aliases_json, definition, version, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(canonical_id) DO UPDATE SET
                    term=excluded.term,
                    aliases_json=excluded.aliases_json,
                    definition=excluded.definition,
                    version=excluded.version,
                    status=excluded.status,
                    updated_at=excluded.updated_at
                """,  # noqa: E501
                (
                    canonical_id,
                    term,
                    json.dumps(aliases or [], ensure_ascii=True),
                    definition,
                    version,
                    status,
                    now,
                    now,
                ),
            )

    def get_term(self, canonical_id: str) -> dict[str, Any] | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM glossary_terms WHERE canonical_id=?", (canonical_id,)
            ).fetchone()
            return dict(row) if row else None

    def list_terms(self) -> list[dict[str, Any]]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT * FROM glossary_terms ORDER BY term").fetchall()
            return [dict(r) for r in rows]

    def search(self, term_like: str, limit: int = 25) -> list[dict[str, Any]]:
        like = f"%{term_like}%"
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT * FROM glossary_terms
                WHERE term LIKE ? OR aliases_json LIKE ?
                ORDER BY term
                LIMIT ?
                """,
                (like, like, limit),
            ).fetchall()
            return [dict(r) for r in rows]


class SchemaRegistry:
    def __init__(self, db_path: Path):
        self.db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)

    def register(
        self, namespace: str, version: int, schema: dict[str, Any], *, status: str = "active"
    ) -> str:
        schema_id = f"{namespace}:v{version}"
        now = datetime.now(timezone.utc).isoformat()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO schema_registry (
                    schema_id, namespace, version, schema_json,
                    status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(schema_id) DO UPDATE SET
                    schema_json=excluded.schema_json,
                    status=excluded.status,
                    updated_at=excluded.updated_at
                """,
                (
                    schema_id,
                    namespace,
                    version,
                    json.dumps(schema, ensure_ascii=True),
                    status,
                    now,
                    now,
                ),
            )
        return schema_id

    def deprecate(self, schema_id: str, replacement_schema_id: str | None = None) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                UPDATE schema_registry
                SET status='deprecated', deprecated_at=?, replacement_schema_id=?, updated_at=?
                WHERE schema_id=?
                """,
                (now, replacement_schema_id, now, schema_id),
            )

    def list_schemas(self, namespace: str | None = None) -> list[dict[str, Any]]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            if namespace:
                rows = conn.execute(
                    "SELECT * FROM schema_registry WHERE namespace=? ORDER BY schema_id",
                    (namespace,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM schema_registry ORDER BY schema_id").fetchall()
            return [dict(r) for r in rows]

    def get(self, schema_id: str) -> dict[str, Any] | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM schema_registry WHERE schema_id=?", (schema_id,)
            ).fetchone()
            return dict(row) if row else None
