"""Stable / deterministic JSON serialisation for the SDK."""

from __future__ import annotations

import json
from typing import Any


def stable_json_dumps(obj: Any, *, indent: int | None = None) -> str:
    """Return a deterministic JSON string with sorted keys.

    Suitable for hashing (snapshot_id computation) and golden-file comparisons.
    """
    return json.dumps(
        obj, sort_keys=True, indent=indent, default=_default_serialiser, ensure_ascii=False
    )


def _default_serialiser(obj: Any) -> Any:
    """Fallback serialiser for types not handled by the standard library."""
    from datetime import date, datetime
    from pathlib import Path
    from uuid import UUID

    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, UUID):
        return str(obj)
    # Pydantic models
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serialisable")
