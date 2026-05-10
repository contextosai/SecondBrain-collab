"""Structured logging helpers with correlation IDs."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any


def log_event(name: str, *, correlation_id: str | None = None, **fields: Any) -> str:
    correlation_id = correlation_id or "corr_unknown"
    payload = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "event": name,
        "correlation_id": correlation_id,
        **fields,
    }
    print(json.dumps(payload, ensure_ascii=True))
    return correlation_id
