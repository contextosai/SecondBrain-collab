"""Persistence of SQL self-correction memories via LongTermMemory.

Extracted from ExecutionGuard. The guard still invokes these functions
but no longer owns the MemoryStore interaction.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from brain.memory import LongTermMemory, MemoryStore, content_hash


def store_correction(db_path: Path, *, content: str) -> bool:
    value = str(content or "").strip()
    if not value:
        return False
    try:
        store = MemoryStore(db_path)
        store.ltm_add(
            LongTermMemory(
                memory_id="",
                status="active",
                category="workflow_correction",
                content=value,
                content_hash=content_hash(value),
                importance=0.7,
                source_type="workflow_guard",
                metadata={"tags": ["workflow", "self_correction"]},
            ),
            dedup=True,
        )
        return True
    except Exception:  # noqa: BLE001
        return False


def persist_corrections(db_path: Path, corrections: list[dict[str, Any]]) -> None:
    if not corrections:
        return
    for correction in corrections:
        detail = correction.get("to_sql") or correction.get("error")
        if not detail:
            continue
        store_correction(db_path, content=f"workflow_sql_correction: {detail}")


__all__ = ["persist_corrections", "store_correction"]
