"""Shared dataclasses for the SB daemon."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class DaemonRuntimeStatus(str, Enum):
    """Overall daemon state as seen by ``sb daemon status``."""

    NOT_STARTED = "not_started"
    RUNNING = "running"
    STALE = "stale"  # heartbeat older than threshold
    STOPPED = "stopped"


@dataclass
class WorkerStats:
    """Per-worker counters emitted on each tick."""

    name: str
    ticks_run: int = 0
    errors: int = 0
    last_error: str = ""
    last_duration_ms: float = 0.0
    last_payload: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "ticks_run": self.ticks_run,
            "errors": self.errors,
            "last_error": self.last_error,
            "last_duration_ms": round(self.last_duration_ms, 2),
            "last_payload": _json_safe_value(self.last_payload)
            if isinstance(self.last_payload, dict)
            else {},
        }


def _json_safe_value(value: Any) -> Any:
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(key): _json_safe_value(item) for key, item in value.items()}
    if isinstance(value, list | tuple | set):
        return [_json_safe_value(item) for item in value]
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError):
        return str(value)
    return value
