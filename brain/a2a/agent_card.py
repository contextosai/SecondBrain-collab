"""A2A agent card registry."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from brain.db.topology import StateDatabase, resolve_db_path
from brain.state.db import get_connection

from .models import A2AAgentCard


@dataclass
class AgentCardRegistry:
    db_path: Path

    def __post_init__(self) -> None:
        self.db_path = resolve_db_path(self.db_path, StateDatabase.RUNTIME)
        self._ensure_table()

    def _ensure_table(self) -> None:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS a2a_agent_cards (
                    agent_id TEXT PRIMARY KEY,
                    card_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )

    def upsert(self, card: A2AAgentCard) -> None:
        if not card.agent_id:
            raise ValueError("A2AAgentCard.agent_id is required for local registry storage.")
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO a2a_agent_cards (agent_id, card_json, updated_at)
                VALUES (?, ?, datetime('now'))
                ON CONFLICT(agent_id) DO UPDATE SET
                    card_json=excluded.card_json,
                    updated_at=excluded.updated_at
                """,
                (card.agent_id, card.model_dump_json(by_alias=True)),
            )

    def get(self, agent_id: str) -> A2AAgentCard | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT card_json FROM a2a_agent_cards WHERE agent_id = ?",
                (agent_id,),
            ).fetchone()
            if not row:
                return None
            return A2AAgentCard.model_validate_json(row["card_json"])

    def list(self) -> list[A2AAgentCard]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT card_json FROM a2a_agent_cards ORDER BY agent_id ASC"
            ).fetchall()
            return [A2AAgentCard.model_validate_json(r["card_json"]) for r in rows]

    def delete(self, agent_id: str) -> bool:
        with get_connection(self.db_path) as conn:
            cursor = conn.execute(
                "DELETE FROM a2a_agent_cards WHERE agent_id = ?",
                (agent_id,),
            )
            return cursor.rowcount > 0
