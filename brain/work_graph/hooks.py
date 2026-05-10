"""Best-effort hooks for keeping the Personal Work Graph warm."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def best_effort_sync_work_graph(db_path: Path, *, reason: str) -> None:
    """Project current work state into graph tables without blocking the caller."""
    try:
        from brain.cli._factory import get_settings

        settings = get_settings()
        best_effort_sync_work_graph_context(
            db_path=db_path,
            vault_path=settings.paths.vault,
            repo_root=settings.shell_exec.cwd_root,
            operator_context=None,
            reason=reason,
        )
    except Exception:
        logger.warning("work graph sync failed after %s", reason, exc_info=True)


def best_effort_sync_work_graph_context(
    *,
    db_path: Path,
    vault_path: Path,
    repo_root: Path | str,
    operator_context: dict[str, Any] | None,
    reason: str,
) -> None:
    """Project current work state plus supplemental operator context into graph tables."""
    try:
        from brain.work_graph.service import WorkGraphService

        service = WorkGraphService(
            db_path=db_path,
            vault_path=vault_path,
            repo_root=Path(repo_root),
        )
        service.sync_graph(operator_context=operator_context)
    except Exception:
        logger.warning("work graph sync failed after %s", reason, exc_info=True)
