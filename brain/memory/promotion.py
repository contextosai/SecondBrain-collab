"""Memory promotion pipeline — working ↔ episodic ↔ durable, with decay.

Codifies how memories move between SecondBrain's three tiers based on
access patterns, age, importance, and chunk quality. Pure rules + an
engine that drives them. Storage adapters are injected so the rules can
be tested without touching SQLite.

Tiers:
  * **Working** (`WorkingMemoryItem`) — per-session scratch. Default
    expiration via ``expires_at``.
  * **Episodic** (`EpisodicEvent`) — per-trace timeline of what happened.
    Survives the session that produced it.
  * **Durable** (`LongTermMemory`) — facts and patterns we expect to
    use across many future sessions. Pinned, important, often-accessed.

Promotion gates use the chunk ``quality_score`` from ``brain.ingest.quality``
when available — noisy memories never get promoted to durable, regardless of
how many times they're referenced.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Optional, Protocol


@dataclass(frozen=True)
class PromotionPolicy:
    """Thresholds that drive working ↔ episodic ↔ durable transitions.

    The defaults are deliberately conservative — better to under-promote
    and let users hand-pin than to promote every transient mention. Tuning
    happens with eval data once the Phase 5 Memory API scorecard is published.
    """

    # working → episodic
    working_to_episodic_min_references: int = 2
    working_to_episodic_window_days: int = 7

    # episodic → durable
    episodic_to_durable_min_references: int = 3
    episodic_to_durable_min_age_days: int = 1
    episodic_to_durable_min_quality: float = 0.4

    # decay
    episodic_decay_after_days: int = 30
    episodic_decay_max_importance: float = 0.3

    # never decay
    pin_overrides_decay: bool = True
    static_overrides_decay: bool = True


@dataclass(frozen=True)
class PromotionDecision:
    """Outcome of evaluating one memory against the policy."""

    action: str  # "promote_to_episodic" | "promote_to_durable" | "decay" | "keep"
    reason: str
    source_id: str
    target_tier: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


# ── Rules (pure functions) ──────────────────────────────────────────────────


def should_promote_working(
    *,
    references: int,
    window_days: int,
    policy: PromotionPolicy,
) -> bool:
    """Working entry promotes to episodic if it was referenced N+ times
    within the configured window."""
    return (
        references >= policy.working_to_episodic_min_references
        and window_days <= policy.working_to_episodic_window_days
    )


def should_promote_episodic(
    *,
    references: int,
    age_days: int,
    quality_score: Optional[float],
    is_pinned: bool,
    policy: PromotionPolicy,
) -> bool:
    """Episodic event promotes to durable if (a) explicitly pinned, OR
    (b) referenced K+ times after D days AND quality score is above the
    minimum (defaulting to "no quality info → assume it passes")."""
    if is_pinned:
        return True
    if references < policy.episodic_to_durable_min_references:
        return False
    if age_days < policy.episodic_to_durable_min_age_days:
        return False
    if quality_score is not None and quality_score < policy.episodic_to_durable_min_quality:
        return False
    return True


def should_decay_episodic(
    *,
    age_days: int,
    importance: float,
    is_pinned: bool,
    is_static: bool,
    policy: PromotionPolicy,
) -> bool:
    """Episodic event decays (forgets) when it's stale, unimportant, and
    not protected by pin/static. Pin and static overrides are configurable
    so callers can opt into harsher cleanup if they want."""
    if policy.pin_overrides_decay and is_pinned:
        return False
    if policy.static_overrides_decay and is_static:
        return False
    return (
        age_days >= policy.episodic_decay_after_days
        and importance <= policy.episodic_decay_max_importance
    )


# ── Storage adapters (Protocols) ────────────────────────────────────────────


class WorkingMemorySource(Protocol):
    """Read-only iterator over working memories with reference stats.

    Implementations return rows like::

        {
            "memory_id": str,
            "content": str,
            "references": int,        # total times accessed since created_at
            "first_seen": datetime,
            "last_seen": datetime,
            "metadata": dict[str, Any],
        }
    """

    def iter_active(self) -> Iterable[dict[str, Any]]: ...


class EpisodicMemorySource(Protocol):
    """Read-only iterator over episodic events with stats."""

    def iter_active(self) -> Iterable[dict[str, Any]]: ...


class PromotionSink(Protocol):
    """Sink that applies promotion / decay decisions to durable storage."""

    def insert_episodic(self, source_id: str, payload: dict[str, Any]) -> str: ...
    def insert_durable(self, source_id: str, payload: dict[str, Any]) -> str: ...
    def mark_forgotten(self, source_id: str, reason: str) -> None: ...


# ── Engine ─────────────────────────────────────────────────────────────────


@dataclass
class PromotionEngine:
    policy: PromotionPolicy = field(default_factory=PromotionPolicy)
    now_fn: Callable[[], datetime] = field(
        default_factory=lambda: lambda: datetime.now(timezone.utc)
    )

    def evaluate_working(self, items: Iterable[dict[str, Any]]) -> list[PromotionDecision]:
        """Evaluate each working memory and decide promote-or-keep."""
        out: list[PromotionDecision] = []
        for item in items:
            references = int(item.get("references", 0))
            first_seen = _parse_dt(item.get("first_seen"))
            now = self.now_fn()
            window_days = (now - first_seen).days if first_seen else 0
            if should_promote_working(
                references=references,
                window_days=window_days,
                policy=self.policy,
            ):
                out.append(
                    PromotionDecision(
                        action="promote_to_episodic",
                        reason=(
                            f"{references} references in {window_days}d "
                            f">= threshold {self.policy.working_to_episodic_min_references}"
                        ),
                        source_id=str(item["memory_id"]),
                        target_tier="episodic",
                        metadata={"references": references, "window_days": window_days},
                    )
                )
            else:
                out.append(
                    PromotionDecision(
                        action="keep",
                        reason="below promotion threshold",
                        source_id=str(item["memory_id"]),
                    )
                )
        return out

    def evaluate_episodic(self, items: Iterable[dict[str, Any]]) -> list[PromotionDecision]:
        """Evaluate each episodic event for promotion to durable OR decay.

        Promotion has higher priority than decay; if a memory qualifies
        for both (rare), promotion wins.
        """
        out: list[PromotionDecision] = []
        for item in items:
            references = int(item.get("references", 0))
            created_at = _parse_dt(item.get("created_at"))
            age_days = (self.now_fn() - created_at).days if created_at else 0
            quality_score = item.get("quality_score")
            quality_score = float(quality_score) if quality_score is not None else None
            is_pinned = bool(item.get("is_pinned", False))
            is_static = bool(item.get("is_static", False))
            importance = float(item.get("importance", 0.5))

            if should_promote_episodic(
                references=references,
                age_days=age_days,
                quality_score=quality_score,
                is_pinned=is_pinned,
                policy=self.policy,
            ):
                reason = (
                    "pinned"
                    if is_pinned
                    else f"{references} references after {age_days}d, quality={quality_score}"
                )
                out.append(
                    PromotionDecision(
                        action="promote_to_durable",
                        reason=reason,
                        source_id=str(item["memory_id"]),
                        target_tier="durable",
                        metadata={
                            "references": references,
                            "age_days": age_days,
                            "quality_score": quality_score,
                            "is_pinned": is_pinned,
                        },
                    )
                )
                continue

            if should_decay_episodic(
                age_days=age_days,
                importance=importance,
                is_pinned=is_pinned,
                is_static=is_static,
                policy=self.policy,
            ):
                out.append(
                    PromotionDecision(
                        action="decay",
                        reason=(
                            f"age {age_days}d >= {self.policy.episodic_decay_after_days}d "
                            f"and importance {importance:.2f} "
                            f"<= {self.policy.episodic_decay_max_importance}"
                        ),
                        source_id=str(item["memory_id"]),
                        metadata={"age_days": age_days, "importance": importance},
                    )
                )
                continue

            out.append(
                PromotionDecision(
                    action="keep",
                    reason="active or protected",
                    source_id=str(item["memory_id"]),
                )
            )
        return out

    def apply(
        self,
        decisions: Iterable[PromotionDecision],
        sink: PromotionSink,
        items_by_id: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, int]:
        """Apply decisions to the sink, returning a counter of actions taken."""
        items_by_id = items_by_id or {}
        counts = {
            "promote_to_episodic": 0,
            "promote_to_durable": 0,
            "decay": 0,
            "keep": 0,
        }
        # Best-effort Prometheus counter import — keep promotion working
        # even when the serve package isn't loaded (e.g. CLI-only paths).
        try:
            from brain.serve.metrics import record_memory_promotion as _record
        except Exception:  # noqa: BLE001
            _record = None  # type: ignore[assignment]

        for d in decisions:
            payload = items_by_id.get(d.source_id, {})
            if d.action == "promote_to_episodic":
                sink.insert_episodic(d.source_id, payload)
            elif d.action == "promote_to_durable":
                sink.insert_durable(d.source_id, payload)
            elif d.action == "decay":
                sink.mark_forgotten(d.source_id, d.reason)
            counts[d.action] = counts.get(d.action, 0) + 1
            if _record is not None:
                try:
                    _record(d.action)
                except Exception:  # noqa: BLE001
                    pass
        return counts

    def run_pass(
        self,
        *,
        working: Iterable[dict[str, Any]] | None = None,
        episodic: Iterable[dict[str, Any]] | None = None,
        sink: PromotionSink | None = None,
    ) -> dict[str, Any]:
        """Run one full promotion pass over working + episodic sources.

        Returns a counter of actions taken plus the underlying decisions
        for callers that want to log or display them. ``sink`` may be None
        for evaluate-only / dry-run mode.
        """
        wm_items = list(working or [])
        ep_items = list(episodic or [])
        wm_decisions = self.evaluate_working(wm_items)
        ep_decisions = self.evaluate_episodic(ep_items)
        counts = {
            "promote_to_episodic": 0,
            "promote_to_durable": 0,
            "decay": 0,
            "keep": 0,
        }
        all_items_by_id: dict[str, dict[str, Any]] = {str(it["memory_id"]): it for it in wm_items}
        all_items_by_id.update({str(it["memory_id"]): it for it in ep_items})

        if sink is not None:
            counts.update(self.apply(wm_decisions, sink, all_items_by_id))
            ep_counts = self.apply(ep_decisions, sink, all_items_by_id)
            for k, v in ep_counts.items():
                counts[k] = counts.get(k, 0) + v
        else:
            for d in list(wm_decisions) + list(ep_decisions):
                counts[d.action] = counts.get(d.action, 0) + 1

        return {
            "counts": counts,
            "decisions": [
                {
                    "action": d.action,
                    "source_id": d.source_id,
                    "reason": d.reason,
                    "target_tier": d.target_tier,
                    "metadata": d.metadata,
                }
                for d in list(wm_decisions) + list(ep_decisions)
            ],
        }


def _parse_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None
