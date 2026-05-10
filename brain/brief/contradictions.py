"""Surface actual unresolved contradictions tracked by Chitta."""

from __future__ import annotations

import logging
from typing import Any

from brain.brief.models import ContradictionRecord

log = logging.getLogger(__name__)

try:
    from brain.antahkarana.chitta.evals import ChittaEvalHarness  # noqa: F401
except Exception:  # pragma: no cover - optional dep guard
    ChittaEvalHarness = None  # type: ignore[assignment]


def surface_contradictions(
    *,
    chitta_store: Any,
    limit: int = 5,
) -> list[ContradictionRecord]:
    """Return up to ``limit`` unresolved tensions with description + severity.

    ``ChittaEvalHarness.eval_contradictions().top_tensions`` already builds
    these dicts; we just wrap them in a typed record.
    """
    if ChittaEvalHarness is None:
        return []

    try:
        harness = ChittaEvalHarness(chitta_store)
        metrics = harness.eval_contradictions()
    except Exception as exc:
        log.debug("eval_contradictions failed: %s", exc)
        return []

    out: list[ContradictionRecord] = []
    for t in (metrics.top_tensions or [])[:limit]:
        try:
            out.append(
                ContradictionRecord(
                    description=str(t.get("description") or ""),
                    severity=float(t.get("severity") or 0.0),
                    memory_a=str(t.get("memory_a") or ""),
                    memory_b=str(t.get("memory_b") or ""),
                )
            )
        except Exception:
            continue
    return out
