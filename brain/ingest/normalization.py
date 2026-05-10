"""Normalization utilities for canonical event envelopes."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4


def normalize_event(source: str, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "event_id": f"evt_{uuid4().hex}",
        "ts": datetime.now(timezone.utc).isoformat(),
        "source": source,
        "event_type": event_type,
        "payload": payload,
    }
