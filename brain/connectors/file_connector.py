"""File-system connector for backfill and replay flows."""

from __future__ import annotations

import json
from pathlib import Path

from .base import ConnectorEvent


class FileConnector:
    name = "file"

    def __init__(self, events_path: Path):
        self.events_path = Path(events_path)

    def pull(self) -> list[ConnectorEvent]:
        if not self.events_path.exists():
            return []
        events: list[ConnectorEvent] = []
        for line in self.events_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if not line.strip():
                continue
            data = json.loads(line)
            events.append(
                ConnectorEvent(
                    source=self.name,
                    event_type=str(data.get("event_type", "unknown")),
                    payload=dict(data.get("payload") or {}),
                )
            )
        return events

    def push(self, event: ConnectorEvent) -> bool:
        self.events_path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "source": event.source,
            "event_type": event.event_type,
            "payload": event.payload,
        }
        with self.events_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=True) + "\n")
        return True
