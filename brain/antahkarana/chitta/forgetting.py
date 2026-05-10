"""Adaptive Forgetting — proactive Chitta memory pruning.

Human brains prune synaptic connections during sleep to prevent overload and
strengthen signal-to-noise ratio.  SecondBrain does this on-demand with
explicit, reversible thresholds.

The forgetting algorithm:
  1. Scan ChittaStore for low-importance memories (importance < threshold).
  2. Apply an age-decay penalty: older memories lose importance faster
     if they have never been consolidated or flagged important.
  3. Mark candidates as ``forgotten=True`` in metadata (non-destructive).
  4. Return a ForgetReport so the caller can audit what was pruned.

Only semantic and episodic memories are pruned; procedural and value
memories are never touched (they encode durable capabilities/beliefs).

Usage::

    pruner = AdaptiveForgetter(config)
    report = pruner.run(chitta_store)
    # report.forgotten_ids   — IDs marked as forgotten
    # report.retained_count  — memories kept
    # report.notes           — explanation of decisions
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from brain.antahkarana.config import AntahkaranaConfig

log = logging.getLogger(__name__)

# Store types eligible for pruning
_PRUNABLE_TYPES = ("episodic", "semantic")
_PROTECTED_TYPES = ("procedural", "value", "preference")

# Defaults
_DEFAULT_IMPORTANCE_THRESHOLD: float = 0.25
_DEFAULT_AGE_DAYS_THRESHOLD: int = 30
_DEFAULT_MAX_PRUNE: int = 100


@dataclass
class ForgetReport:
    forgotten_ids: list[str] = field(default_factory=list)
    retained_count: int = 0
    skipped_protected: int = 0
    notes: list[str] = field(default_factory=list)

    @property
    def forgotten_count(self) -> int:
        return len(self.forgotten_ids)

    def to_dict(self) -> dict[str, Any]:
        return {
            "forgotten_count": self.forgotten_count,
            "forgotten_ids": self.forgotten_ids,
            "retained_count": self.retained_count,
            "skipped_protected": self.skipped_protected,
            "notes": self.notes,
        }


class AdaptiveForgetter:
    """Proactively prune stale, low-value Chitta memories."""

    def __init__(
        self,
        config: AntahkaranaConfig | None = None,
        *,
        importance_threshold: float = _DEFAULT_IMPORTANCE_THRESHOLD,
        age_days_threshold: int = _DEFAULT_AGE_DAYS_THRESHOLD,
        max_prune: int = _DEFAULT_MAX_PRUNE,
    ) -> None:
        self._config = config or AntahkaranaConfig()
        self._importance_threshold = importance_threshold
        self._age_days = age_days_threshold
        self._max_prune = max_prune

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def run(self, chitta_store: Any, *, top_k: int = 500) -> ForgetReport:
        """Scan ChittaStore and mark stale memories as forgotten.

        Parameters
        ----------
        chitta_store:
            ChittaStore with ``recall()`` and ``update_metadata()`` methods.
        top_k:
            How many memories to inspect per store type.
        """
        report = ForgetReport()

        for store_type in _PRUNABLE_TYPES:
            try:
                memories = chitta_store.recall(query="", store_types=[store_type], top_k=top_k)
            except Exception as exc:
                report.notes.append(f"recall({store_type}) failed: {exc}")
                continue

            for mem in memories:
                if len(report.forgotten_ids) >= self._max_prune:
                    break

                if self._is_protected(mem):
                    report.skipped_protected += 1
                    continue

                score = self._decay_score(mem)
                if score < self._importance_threshold:
                    mem_id = str(getattr(mem, "id", "") or "")
                    if mem_id:
                        try:
                            if hasattr(chitta_store, "update_metadata"):
                                existing_meta = dict(getattr(mem, "metadata", {}) or {})
                                existing_meta["forgotten"] = True
                                existing_meta["forget_score"] = round(score, 4)
                                chitta_store.update_metadata(mem_id, existing_meta)
                            report.forgotten_ids.append(mem_id)
                        except Exception as exc:
                            log.debug("forgetting update_metadata failed: %s", exc)
                else:
                    report.retained_count += 1

        report.notes.append(
            f"pruned {report.forgotten_count} memories, "
            f"retained {report.retained_count}, "
            f"protected {report.skipped_protected}"
        )
        log.info(
            "adaptive_forgetting: pruned=%d retained=%d",
            report.forgotten_count,
            report.retained_count,
        )
        return report

    # ------------------------------------------------------------------
    # Scoring
    # ------------------------------------------------------------------

    def _decay_score(self, memory: Any) -> float:
        """Compute effective importance after age decay."""
        importance = float(getattr(memory, "importance", 0.5) or 0.5)

        # Don't decay memories that were explicitly consolidated or synthesized
        meta = getattr(memory, "metadata", {}) or {}
        if isinstance(meta, dict) and (meta.get("consolidation") or meta.get("synthesis")):
            return importance  # protected by synthesis/consolidation flag

        age_days = self._age_in_days(memory)
        if age_days <= 0:
            return importance

        # Exponential decay: score × e^(-λ × age_days)
        # λ chosen so that a memory at threshold exactly hits floor after age_days_threshold
        decay_lambda = 1.0 / max(self._age_days, 1)
        decay_factor = math.exp(-decay_lambda * age_days)
        return importance * decay_factor

    @staticmethod
    def _age_in_days(memory: Any) -> float:
        """Days since memory was created."""
        ts = getattr(memory, "created_at", None) or getattr(memory, "timestamp", None)
        if ts is None:
            return 0.0
        try:
            if isinstance(ts, str):
                ts = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            if isinstance(ts, datetime):
                now = datetime.now(timezone.utc)
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                return max(0.0, (now - ts).total_seconds() / 86400.0)
        except Exception:
            pass
        return 0.0

    @staticmethod
    def _is_protected(memory: Any) -> bool:
        """Return True if this memory must never be pruned."""
        store_type = str(getattr(memory, "store_type", "") or "")
        if store_type in _PROTECTED_TYPES:
            return True
        meta = getattr(memory, "metadata", {}) or {}
        if isinstance(meta, dict):
            return bool(meta.get("pinned") or meta.get("protected"))
        return False
