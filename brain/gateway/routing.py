"""Identity and agent routing helpers for gateway runtime."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from brain.db.topology import StateDatabase, resolve_db_path
from brain.gateway.config import AgentConfig, GatewayConfig
from brain.gateway.envelope import MessageEnvelope
from brain.state.db import get_connection


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_person_id(value: str | None) -> str:
    raw = str(value or "").strip()
    cleaned = re.sub(r"[^A-Za-z0-9_.-]", "_", raw)
    cleaned = re.sub(r"_+", "_", cleaned).strip("._-")
    cleaned = re.sub(r"[._-]{2,}", "_", cleaned)
    cleaned = cleaned.strip("._-")
    return cleaned[:96]


@dataclass(frozen=True)
class RouteResult:
    person_id: str
    agent: AgentConfig
    normalized_text: str
    session_id: str


class IdentityRouter:
    """Resolve person identity, agent route, and session key."""

    def __init__(self, db_path: Path, config: GatewayConfig):
        self.db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
        self.config = config

    def resolve(
        self, envelope: MessageEnvelope, *, explicit_agent: str | None = None
    ) -> RouteResult:
        person_hint = envelope.metadata.get("person_id")
        person_id = self.resolve_person_id(
            channel=envelope.channel,
            external_peer_id=envelope.peer_id,
            person_hint=str(person_hint) if person_hint else None,
        )
        agent, normalized_text = self.route_agent(envelope.text, explicit_agent=explicit_agent)
        session_base = envelope.session_key(scope=self.config.session_scope, person_id=person_id)
        session_id = f"{agent.id}:{session_base}"
        return RouteResult(
            person_id=person_id,
            agent=agent,
            normalized_text=normalized_text,
            session_id=session_id,
        )

    def resolve_person_id(
        self,
        *,
        channel: str,
        external_peer_id: str,
        person_hint: str | None,
    ) -> str:
        with get_connection(self.db_path) as conn:
            conn.row_factory = None
            if person_hint:
                person = _normalize_person_id(person_hint)
                if person:
                    conn.execute(
                        """
                        INSERT INTO identities (person_id, channel, external_peer_id, verified, created_at)
                        VALUES (?, ?, ?, 1, ?)
                        ON CONFLICT(channel, external_peer_id) DO UPDATE SET
                            person_id = excluded.person_id,
                            verified = 1
                        """,  # noqa: E501
                        (person, channel, external_peer_id, _utc_now()),
                    )
                    return person

            row = conn.execute(
                """
                SELECT person_id
                FROM identities
                WHERE channel = ? AND external_peer_id = ?
                LIMIT 1
                """,
                (channel, external_peer_id),
            ).fetchone()
            if row is not None:
                return str(row[0])

            digest = hashlib.sha256(f"{channel}:{external_peer_id}".encode("utf-8")).hexdigest()
            person = f"person_{digest[:24]}"
            conn.execute(
                """
                INSERT INTO identities (person_id, channel, external_peer_id, verified, created_at)
                VALUES (?, ?, ?, 0, ?)
                """,
                (person, channel, external_peer_id, _utc_now()),
            )
            return person

    def link_identity(
        self,
        *,
        person_id: str,
        channel: str,
        external_peer_id: str,
        verified: bool = True,
    ) -> None:
        person = str(person_id).strip()
        person = _normalize_person_id(person)
        chan = str(channel).strip()
        peer = str(external_peer_id).strip()
        if not person or not chan or not peer:
            raise ValueError("person_id, channel, and external_peer_id are required.")
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO identities (person_id, channel, external_peer_id, verified, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(channel, external_peer_id) DO UPDATE SET
                    person_id = excluded.person_id,
                    verified = excluded.verified
                """,
                (person, chan, peer, 1 if verified else 0, _utc_now()),
            )

    def unlink_identity(self, *, channel: str, external_peer_id: str) -> bool:
        chan = str(channel).strip()
        peer = str(external_peer_id).strip()
        if not chan or not peer:
            raise ValueError("channel and external_peer_id are required.")
        with get_connection(self.db_path) as conn:
            cursor = conn.execute(
                """
                DELETE FROM identities
                WHERE channel = ? AND external_peer_id = ?
                """,
                (chan, peer),
            )
            return int(cursor.rowcount or 0) > 0

    def list_identities(
        self,
        *,
        person_id: str | None = None,
        channel: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, str | int]]:
        safe_limit = max(1, min(1000, int(limit)))
        person = _normalize_person_id(person_id)
        chan = str(channel or "").strip()
        with get_connection(self.db_path) as conn:
            conn.row_factory = None
            if person and chan:
                rows = conn.execute(
                    """
                    SELECT person_id, channel, external_peer_id, verified, created_at
                    FROM identities
                    WHERE person_id = ? AND channel = ?
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (person, chan, safe_limit),
                ).fetchall()
            elif person:
                rows = conn.execute(
                    """
                    SELECT person_id, channel, external_peer_id, verified, created_at
                    FROM identities
                    WHERE person_id = ?
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (person, safe_limit),
                ).fetchall()
            elif chan:
                rows = conn.execute(
                    """
                    SELECT person_id, channel, external_peer_id, verified, created_at
                    FROM identities
                    WHERE channel = ?
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (chan, safe_limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT person_id, channel, external_peer_id, verified, created_at
                    FROM identities
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (safe_limit,),
                ).fetchall()
        return [
            {
                "person_id": str(row[0]),
                "channel": str(row[1]),
                "external_peer_id": str(row[2]),
                "verified": int(row[3] or 0),
                "created_at": str(row[4]),
            }
            for row in rows
        ]

    def route_agent(self, text: str, *, explicit_agent: str | None) -> tuple[AgentConfig, str]:
        if explicit_agent:
            agent = self.config.get_agent(explicit_agent)
            if agent is not None:
                return agent, text.strip()

        stripped = text.strip()
        for agent in self.config.agents:
            for prefix in agent.routing_prefixes:
                normalized_prefix = prefix.strip()
                if normalized_prefix and stripped.startswith(normalized_prefix):
                    normalized = stripped[len(normalized_prefix) :].strip() or stripped
                    return agent, normalized

        if not self.config.agents:
            raise ValueError("Gateway config has no agents.")
        return self.config.agents[0], stripped
