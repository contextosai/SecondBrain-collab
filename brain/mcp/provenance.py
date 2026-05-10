"""Provenance helpers for compiled MCP resources."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from typing import Any


def build_provenance(
    *, server_id: str, resource_uri: str, payload: dict[str, Any]
) -> dict[str, Any]:
    return {
        "provider": "mcp",
        "server_id": server_id,
        "resource_uri": resource_uri,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "payload_keys": sorted(str(key) for key in payload.keys()),
    }


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
