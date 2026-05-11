"""SQLite-backed context graph store."""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from brain.db.migrator import run_migrations
from brain.db.topology import StateDatabase, domain_migrations_dir, resolve_db_path
from brain.state.db import get_connection

from .models import GraphEdge, GraphNode

if TYPE_CHECKING:
    from brain.ontology.service import OntologyService

logger = logging.getLogger(__name__)


class ContextGraphStore:
    """Persist and query graph nodes/edges in the local SQLite state DB."""

    def __init__(self, db_path: Path, ontology_service: "OntologyService | None" = None):
        self.db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)
        run_migrations(
            self.db_path,
            migrations_dir=domain_migrations_dir(StateDatabase.KNOWLEDGE),
        )
        self.ontology_service = ontology_service

    def upsert_node(self, node: GraphNode) -> None:
        if self.ontology_service is not None:
            if not self.ontology_service.is_valid_entity_type(node.node_type):
                logger.warning(
                    "unrecognized node_type %r for node %s — not in ontology",
                    node.node_type,
                    node.node_id,
                )
        now = datetime.now(timezone.utc).isoformat()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO graph_nodes (node_id, node_type, name, source_path, metadata_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(node_id) DO UPDATE SET
                    node_type=excluded.node_type,
                    name=excluded.name,
                    source_path=excluded.source_path,
                    metadata_json=excluded.metadata_json,
                    updated_at=excluded.updated_at
                """,  # noqa: E501
                (
                    node.node_id,
                    node.node_type,
                    node.name,
                    node.source_path,
                    json.dumps(node.metadata, ensure_ascii=True),
                    now,
                    now,
                ),
            )

    def upsert_edge(self, edge: GraphEdge) -> None:
        if self.ontology_service is not None:
            if edge.edge_type not in self.ontology_service.valid_relation_types():
                logger.warning(
                    "unrecognized edge_type %r for edge %s — not in ontology",
                    edge.edge_type,
                    edge.edge_id,
                )
        now = datetime.now(timezone.utc).isoformat()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO graph_edges (
                    edge_id, from_node_id, to_node_id, edge_type,
                    evidence_path, evidence_line, metadata_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    edge.edge_id,
                    edge.from_node_id,
                    edge.to_node_id,
                    edge.edge_type,
                    edge.evidence_path,
                    edge.evidence_line,
                    json.dumps(edge.metadata, ensure_ascii=True),
                    now,
                ),
            )

    def query_nodes(self, query: str, limit: int = 25) -> list[dict[str, Any]]:
        q = query.strip()
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            if q.lower().startswith("type:"):
                node_type = q.split(":", 1)[1].strip()
                rows = conn.execute(
                    """
                    SELECT node_id, node_type, name, source_path, metadata_json
                    FROM graph_nodes
                    WHERE node_type = ?
                    ORDER BY name ASC
                    LIMIT ?
                    """,
                    (node_type, limit),
                ).fetchall()
            else:
                like = f"%{q}%"
                rows = conn.execute(
                    """
                    SELECT node_id, node_type, name, source_path, metadata_json
                    FROM graph_nodes
                    WHERE name LIKE ? OR source_path LIKE ?
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (like, like, limit),
                ).fetchall()
            return [dict(row) for row in rows]

    def get_node_with_neighbors(self, node_id: str, limit: int = 50) -> dict[str, Any] | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            node = conn.execute(
                """
                SELECT node_id, node_type, name, source_path, metadata_json
                FROM graph_nodes
                WHERE node_id = ?
                """,
                (node_id,),
            ).fetchone()
            if not node:
                return None

            edges = conn.execute(
                """
                SELECT
                    e.edge_id,
                    e.edge_type,
                    e.evidence_path,
                    e.evidence_line,
                    e.from_node_id,
                    e.to_node_id,
                    n2.node_type AS neighbor_type,
                    n2.name AS neighbor_name
                FROM graph_edges e
                JOIN graph_nodes n2 ON n2.node_id = CASE
                    WHEN e.from_node_id = ? THEN e.to_node_id
                    ELSE e.from_node_id
                END
                WHERE e.from_node_id = ? OR e.to_node_id = ?
                ORDER BY e.created_at DESC
                LIMIT ?
                """,
                (node_id, node_id, node_id, limit),
            ).fetchall()

        result = dict(node)
        result["neighbors"] = [dict(row) for row in edges]
        return result

    def counts(self) -> dict[str, int]:
        with get_connection(self.db_path) as conn:
            node_count = conn.execute("SELECT COUNT(*) FROM graph_nodes").fetchone()[0]
            edge_count = conn.execute("SELECT COUNT(*) FROM graph_edges").fetchone()[0]
        return {"nodes": node_count, "edges": edge_count}

    def upsert_project_dependency(
        self,
        from_node_id: str,
        to_node_id: str,
        *,
        dependency_type: str = "depends_on",
    ) -> None:
        """Upsert a ``project_depends_on`` edge between two already-upserted project nodes.

        Callers provide pre-computed node IDs (from :func:`_stable_node_id`).
        The edge is idempotent — calling it multiple times with the same pair is safe.
        """
        import hashlib

        edge_id = (
            "edge_"
            + hashlib.sha1(
                f"{from_node_id}:project_depends_on:{to_node_id}".encode("utf-8")
            ).hexdigest()[:16]
        )
        self.upsert_edge(
            GraphEdge(
                edge_id=edge_id,
                from_node_id=from_node_id,
                to_node_id=to_node_id,
                edge_type="project_depends_on",
                metadata={"dependency_type": dependency_type},
            )
        )
