"""SQLite-backed store for ConciergeSession objects.

Schema
------
table concierge_sessions
  session_id  TEXT PRIMARY KEY
  user_id     TEXT
  data        TEXT  (JSON blob of ConciergeSession.to_dict())
  created_at  TEXT
  updated_at  TEXT
"""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from typing import Any

from .schemas import (
    ConciergePreferences,
    ConciergeSession,
    DisruptionEvent,
    ReplanResult,
    TripPack,
    EmergencyInfo,
    ItineraryDay,
)

logger = logging.getLogger(__name__)

_DDL = """
CREATE TABLE IF NOT EXISTS concierge_sessions (
    session_id  TEXT PRIMARY KEY,
    user_id     TEXT NOT NULL DEFAULT 'default',
    data        TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cs_user ON concierge_sessions (user_id);
"""


class ConciergeSessionStore:
    """Thin SQLite store for ConciergeSession; JSON-blobs the full session."""

    def __init__(self, db_path: str | Path) -> None:
        self._db = Path(db_path)
        self._db.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    # ── Setup ─────────────────────────────────────────────────────────────────

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.executescript(_DDL)

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    # ── CRUD ──────────────────────────────────────────────────────────────────

    def save(self, session: ConciergeSession) -> None:
        """Upsert a session."""
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO concierge_sessions (session_id, user_id, data, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    data       = excluded.data,
                    updated_at = excluded.updated_at
                """,
                (
                    session.session_id,
                    session.user_id,
                    json.dumps(session.to_dict()),
                    session.created_at,
                    session.updated_at,
                ),
            )

    def load(self, session_id: str) -> ConciergeSession | None:
        """Return a session or None if not found."""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT data FROM concierge_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        if row is None:
            return None
        try:
            return _session_from_dict(json.loads(row["data"]))
        except Exception as exc:
            logger.warning("concierge_store: could not deserialize session %s: %s", session_id, exc)
            return None

    def list_sessions(self, user_id: str = "") -> list[dict[str, Any]]:
        """Return summary rows for a user (or all if user_id is empty)."""
        with self._conn() as conn:
            if user_id:
                rows = conn.execute(
                    "SELECT session_id, user_id, created_at, updated_at FROM concierge_sessions "
                    "WHERE user_id = ? ORDER BY updated_at DESC",
                    (user_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT session_id, user_id, created_at, updated_at FROM concierge_sessions "
                    "ORDER BY updated_at DESC"
                ).fetchall()
        return [dict(r) for r in rows]

    def delete(self, session_id: str) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM concierge_sessions WHERE session_id = ?", (session_id,))


# ── Deserialization helpers ───────────────────────────────────────────────────


def _session_from_dict(d: dict[str, Any]) -> ConciergeSession:
    prefs = ConciergePreferences.from_dict(d.get("preferences") or {})

    trip_pack: TripPack | None = None
    raw_pack = d.get("trip_pack")
    if raw_pack and isinstance(raw_pack, dict):
        trip_pack = _pack_from_dict(raw_pack)

    disruption_history = [_disruption_from_dict(e) for e in (d.get("disruption_history") or [])]
    replan_history = [_replan_from_dict(r) for r in (d.get("replan_history") or [])]

    session = ConciergeSession(
        session_id=d["session_id"],
        user_id=d.get("user_id", "default"),
        preferences=prefs,
        active_plan=d.get("active_plan") or {},
        trip_pack=trip_pack,
        disruption_history=disruption_history,
        replan_history=replan_history,
        created_at=d.get("created_at", ""),
        updated_at=d.get("updated_at", ""),
    )
    return session


def _pack_from_dict(d: dict[str, Any]) -> TripPack:
    itinerary = tuple(
        ItineraryDay(
            day=day["day"],
            date=day["date"],
            activities=tuple(day.get("activities", [])),
            meals=tuple(day.get("meals", [])),
            accommodation=day.get("accommodation", ""),
            transport=day.get("transport", ""),
            notes=day.get("notes", ""),
        )
        for day in (d.get("itinerary") or [])
    )
    raw_ei = d.get("emergency_info") or {}
    ei = EmergencyInfo(
        police=raw_ei.get("police", "100"),
        ambulance=raw_ei.get("ambulance", "108"),
        fire=raw_ei.get("fire", "101"),
        tourist_helpline=raw_ei.get("tourist_helpline", "1800-111-363"),
        hospital=raw_ei.get("hospital", ""),
        nearest_embassy=raw_ei.get("nearest_embassy", ""),
        notes=raw_ei.get("notes", ""),
    )
    return TripPack(
        trip_id=d.get("trip_id", ""),
        title=d.get("title", ""),
        origin=d.get("origin", ""),
        destination=d.get("destination", ""),
        date_start=d.get("date_start", ""),
        date_end=d.get("date_end", ""),
        itinerary=itinerary,
        flight_summary=d.get("flight_summary", ""),
        hotel_summary=d.get("hotel_summary", ""),
        food_guide=tuple(d.get("food_guide") or []),
        check_in_notes=tuple(d.get("check_in_notes") or []),
        emergency_info=ei,
        total_cost=float(d.get("total_cost", 0)),
        currency=d.get("currency", "INR"),
        generated_at=d.get("generated_at", ""),
        shareable_text=d.get("shareable_text", ""),
    )


def _disruption_from_dict(d: dict[str, Any]) -> DisruptionEvent:
    return DisruptionEvent(
        event_id=d.get("event_id", ""),
        event_type=d.get("event_type", "unknown"),
        affected_component=d.get("affected_component", ""),
        description=d.get("description", ""),
        severity=d.get("severity", "medium"),
        detected_at=d.get("detected_at", ""),
        metadata=dict(d.get("metadata") or {}),
    )


def _replan_from_dict(d: dict[str, Any]) -> ReplanResult:
    disruption = _disruption_from_dict(d.get("disruption") or {})
    pack: TripPack | None = None
    raw_pack = d.get("trip_pack")
    if raw_pack and isinstance(raw_pack, dict):
        pack = _pack_from_dict(raw_pack)
    return ReplanResult(
        original_plan_id=d.get("original_plan_id", ""),
        new_plan_id=d.get("new_plan_id", ""),
        disruption=disruption,
        changes=list(d.get("changes") or []),
        preserved=list(d.get("preserved") or []),
        cost_delta=float(d.get("cost_delta", 0)),
        confidence=float(d.get("confidence", 0)),
        trip_pack=pack,
        replanned_at=d.get("replanned_at", ""),
        fallback_used=bool(d.get("fallback_used", False)),
    )
