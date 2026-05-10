"""Deterministic capability result cache."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from brain.state.db import get_connection
from brain.db.topology import StateDatabase, resolve_db_path


class ActionCache:
    def __init__(self, db_path: Path, ttl_seconds: int = 300):
        self.db_path = resolve_db_path(db_path, StateDatabase.WORK)
        self.ttl_seconds = ttl_seconds

    @staticmethod
    def make_key(capability: str, args: dict[str, Any]) -> tuple[str, str]:
        args_json = json.dumps(args, sort_keys=True, ensure_ascii=True)
        args_hash = hashlib.sha1(args_json.encode("utf-8")).hexdigest()
        return f"{capability}:{args_hash}", args_hash

    def get(self, capability: str, args: dict[str, Any]) -> dict[str, Any] | None:
        cache_key, _ = self.make_key(capability, args)
        now = datetime.now(timezone.utc).isoformat()
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT result_json FROM action_cache
                WHERE cache_key = ? AND (expires_at IS NULL OR expires_at > ?)
                """,
                (cache_key, now),
            ).fetchone()
            if not row:
                return None
            return json.loads(row["result_json"])

    def set(self, capability: str, args: dict[str, Any], result: dict[str, Any]) -> None:
        cache_key, args_hash = self.make_key(capability, args)
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        expires = (now_dt + timedelta(seconds=self.ttl_seconds)).isoformat()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO action_cache (
                    cache_key, capability, args_hash, result_json, created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    result_json=excluded.result_json,
                    created_at=excluded.created_at,
                    expires_at=excluded.expires_at
                """,
                (
                    cache_key,
                    capability,
                    args_hash,
                    json.dumps(result, ensure_ascii=True),
                    now,
                    expires,
                ),
            )
