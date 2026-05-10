"""Personal Work Graph service layer."""

from __future__ import annotations

from typing import Any

__all__ = ["WorkGraphService", "best_effort_sync_work_graph"]


def __getattr__(name: str) -> Any:
    if name == "WorkGraphService":
        from .service import WorkGraphService

        return WorkGraphService
    if name == "best_effort_sync_work_graph":
        from .hooks import best_effort_sync_work_graph

        return best_effort_sync_work_graph
    raise AttributeError(name)
