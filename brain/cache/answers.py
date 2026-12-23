"""When an earlier `sb ask` answer may be shown again.

An answer is only as good as what it was drawn from. Reusing one because the
question matches repeats yesterday's facts after the note behind them was edited.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Any

from brain.cache.response_cache import ResponseCache
from brain.db.topology import StateDatabase, resolve_db_path


def open_answer_cache(settings: Any) -> ResponseCache:
    """Return the cache that `sb ask` fills and `sb cache` inspects and clears.

    Similar questions do not share answers here. Questions about notes often differ
    by one name or date, which is the part that matters.
    """
    return ResponseCache(
        db_path=Path(settings.paths.state_dir) / "response_cache.db", semantic_enabled=False
    )


def answer_cache_key(
    settings: Any, question: str, *, provider: str | None, model: str | None, top_k: int
) -> tuple[str, list[dict[str, Any]]]:
    """Return the ``(model, messages)`` pair that identifies an answer.

    The date is part of it because questions say "today" and "this week".
    """
    provider = provider or settings.chat.default_provider
    if provider == settings.chat.default_provider:
        model = model or settings.chat.default_model
    drawn_from = {
        "day": date.today().isoformat(),
        "knowledge": knowledge_stamp(settings),
        "top_k": top_k,
    }
    return f"{provider}:{model or 'default'}", [
        {"role": "system", "content": drawn_from},
        {"role": "user", "content": question},
    ]


def is_reusable(result: Any) -> bool:
    """Whether *result* would still be right if the same question came again.

    Failures are not, or "model is not running" would outlive the restart. Results
    of queries and workflows depend on activity the stamp does not cover.

    `result.degraded` is too broad to use. It is also set on every install without
    the optional vector search, where answers are otherwise complete.
    """
    model_failed = (result.debug.get("synthesis_meta") or {}).get("degraded")
    return bool(result.answer) and not (
        model_failed or result.sql_executed or result.workflow_run or result.action_results
    )


def knowledge_stamp(settings: Any) -> str:
    """Return a value that changes when the notes, or anything learned from them, do."""
    digest = hashlib.sha256()
    for part in _note_states(Path(settings.paths.vault)):
        digest.update(part.encode())
    for database in StateDatabase:
        # Asking a question writes to the runtime database, so it always differs.
        if database is not StateDatabase.RUNTIME:
            for part in _table_states(resolve_db_path(settings.paths.db_path, database)):
                digest.update(part.encode())
    return digest.hexdigest()


def _note_states(vault: Path) -> Iterator[str]:
    for folder, subfolders, files in os.walk(vault):
        # Obsidian rewrites .obsidian/ whenever it is used. Notes there are not read.
        subfolders[:] = sorted(name for name in subfolders if not name.startswith("."))
        for name in sorted(files):
            path = Path(folder, name)
            try:
                info = path.stat()
            except OSError:  # removed meanwhile, or a dangling link
                continue
            yield f"{path}|{info.st_mtime_ns}|{info.st_size}\n"


def _table_states(db_path: Path) -> Iterator[str]:
    """Row count and latest change of each table.

    File times are no use: opening the memory database already touches it.
    """
    if not db_path.exists():
        return
    try:
        with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)) as conn:
            tables = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
                " AND sql NOT LIKE 'CREATE VIRTUAL%' ORDER BY name"
            ).fetchall()
            for (table,) in tables:
                columns = {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}
                latest = "MAX(updated_at)" if "updated_at" in columns else "NULL"
                state = conn.execute(f'SELECT COUNT(*), {latest} FROM "{table}"').fetchone()
                yield f"{db_path.name}|{table}|{state}\n"
    except sqlite3.Error:
        # Unknown is not unchanged: a stamp that never repeats means a fresh answer.
        yield f"{db_path.name}|unreadable|{time.time_ns()}\n"
