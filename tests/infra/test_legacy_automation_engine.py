from __future__ import annotations

from typing import Any

from brain.automations.engine import AutomationEngine


class _ContextDB:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.rows = rows or []
        self.queries: list[tuple[str, int]] = []

    def search_context(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        self.queries.append((query, limit))
        return self.rows


def test_automation_engine_without_handlers_is_noop() -> None:
    db = _ContextDB([{"text": "context"}])
    engine = AutomationEngine(db, context_query="context")

    assert engine.run_automations() == 0
    assert db.queries == []


def test_automation_engine_runs_registered_handlers_with_real_query() -> None:
    db = _ContextDB([{"text": "context"}])
    seen: list[list[dict[str, Any]]] = []
    engine = AutomationEngine(db, context_query="context")
    engine.register(seen.append)

    assert engine.run_automations() == 1
    assert db.queries == [("context", 100)]
    assert seen == [[{"text": "context"}]]
