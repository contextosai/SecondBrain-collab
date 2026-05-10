"""Backfill and replay helpers for canonical events."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from brain.state import EventLog


class ReplayService:
    def __init__(self, event_log: EventLog):
        self.event_log = event_log

    def export_events(
        self, out_path: Path, event_type: str | None = None, limit: int = 500
    ) -> Path:
        rows = self.event_log.get_recent_events(limit=limit, event_type=event_type)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("w", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=True) + "\n")
        return out_path

    def replay_jsonl(self, in_path: Path, actor: str = "replay") -> int:
        if not in_path.exists():
            return 0
        count = 0
        for line in in_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            self.event_log.log_event(
                event_type=f"replay:{row.get('event_type', 'unknown')}",
                actor=actor,
                session_id=row.get("session_id"),
                inputs={"original_event_id": row.get("event_id")},
                outputs={"replayed_at": datetime.now(timezone.utc).isoformat()},
                artifacts=row.get("artifacts_json") or [],
                status="completed",
                latency_ms=0,
            )
            count += 1
        return count
