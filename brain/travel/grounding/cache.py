"""SQLite-backed TTL cache for Maps Grounding responses.

Cache key: sha256(normalized_query + rounded_lat_lng + model + enable_widget)
TTL default: 6 hours (configurable via SB_TRAVEL_MAPS_GROUNDING_CACHE_TTL_SECONDS)

Stored columns:
  cache_key TEXT PRIMARY KEY
  response_json TEXT          -- JSON-serialised MapsGroundingResponse
  created_at INTEGER          -- Unix epoch seconds
  ttl_seconds INTEGER
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Optional

from brain.db.topology import StateDatabase, resolve_db_path

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS maps_grounding_cache (
    cache_key   TEXT PRIMARY KEY,
    response_json TEXT NOT NULL,
    created_at  INTEGER NOT NULL,
    ttl_seconds INTEGER NOT NULL DEFAULT 21600
);
"""


class GroundingCache:
    """Local SQLite cache for grounding responses."""

    def __init__(
        self,
        db_path: Path | str,
        default_ttl_seconds: int = 21600,
    ) -> None:
        self._db_path = resolve_db_path(Path(db_path), StateDatabase.TRAVEL)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._default_ttl = default_ttl_seconds
        self._init_db()

    # ── Setup ─────────────────────────────────────────────────────────────────

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, timeout=5)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(_SCHEMA)

    # ── Public API ────────────────────────────────────────────────────────────

    def get(self, cache_key: str) -> Optional[dict]:
        """Return cached response dict, or None if absent / expired."""
        try:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT response_json, created_at, ttl_seconds "
                    "FROM maps_grounding_cache WHERE cache_key = ?",
                    (cache_key,),
                ).fetchone()
            if row is None:
                return None
            age = int(time.time()) - row["created_at"]
            if age > row["ttl_seconds"]:
                self.delete(cache_key)
                return None
            return json.loads(row["response_json"])
        except Exception as exc:
            logger.debug("grounding_cache.get error: %s", exc)
            return None

    def set(
        self,
        cache_key: str,
        response_dict: dict,
        ttl_seconds: int | None = None,
    ) -> None:
        """Persist a response dict under cache_key with TTL."""
        ttl = ttl_seconds if ttl_seconds is not None else self._default_ttl
        try:
            with self._connect() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO maps_grounding_cache "
                    "(cache_key, response_json, created_at, ttl_seconds) "
                    "VALUES (?, ?, ?, ?)",
                    (cache_key, json.dumps(response_dict), int(time.time()), ttl),
                )
        except Exception as exc:
            logger.debug("grounding_cache.set error: %s", exc)

    def delete(self, cache_key: str) -> None:
        """Remove a specific cache entry."""
        try:
            with self._connect() as conn:
                conn.execute(
                    "DELETE FROM maps_grounding_cache WHERE cache_key = ?",
                    (cache_key,),
                )
        except Exception as exc:
            logger.debug("grounding_cache.delete error: %s", exc)

    def purge_expired(self) -> int:
        """Delete all expired rows. Returns number deleted."""
        try:
            now = int(time.time())
            with self._connect() as conn:
                cur = conn.execute(
                    "DELETE FROM maps_grounding_cache WHERE (? - created_at) > ttl_seconds",
                    (now,),
                )
                return cur.rowcount
        except Exception as exc:
            logger.debug("grounding_cache.purge_expired error: %s", exc)
            return 0
