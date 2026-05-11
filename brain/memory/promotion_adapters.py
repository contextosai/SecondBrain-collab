"""Storage adapters that wire the pure PromotionEngine rules to MemoryStore.

The promotion engine in :mod:`brain.memory.promotion` operates on plain
dicts so the rules are testable without SQLite. These adapters bridge the
real :class:`MemoryStore` into the engine's :class:`Protocol` contracts.

Stable id encoding (all adapters use these prefixes so the sink can route
correctly):

  * ``wm:{session_id}:{memory_type}:{key}`` — working memory item
  * ``ep:{event_id}``                       — episodic event
  * ``ltm:{memory_id}``                     — durable long-term memory

References are computed conservatively from currently-available signals:

  * Working memory: count of distinct sessions where the same
    ``(memory_type, key)`` combination appears. A user (or agent) who
    re-derives the same fact across multiple sessions is signalling that
    the fact is durable.
  * Episodic events: prefer the real ``access_count`` column (migration
    006) once it has been touched at least once. When ``access_count == 0``
    we fall back to the legacy entity-overlap proxy — count events sharing
    >= 2 entity overlaps — so events that pre-date the counter still get
    evaluated by the engine. The yielded payload exposes a
    ``references_source`` field (``"access_count"`` or
    ``"entity_overlap_proxy"``) so callers can tell which signal drove the
    decision.

The pinned/static/importance signals come straight from
:class:`brain.memory.models.LongTermMemory` and are honoured as-is.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any, Iterable

from brain.memory.models import EpisodicEvent, LongTermMemory, WorkingMemoryItem
from brain.memory.store import MemoryStore


@dataclass
class MemoryStoreSource:
    """Read-only adapter that yields promotion-ready dicts from MemoryStore."""

    store: MemoryStore
    working_limit: int = 5000
    episodic_limit: int = 5000

    # ── working memory ─────────────────────────────────────────────────────

    def iter_working(self) -> Iterable[dict[str, Any]]:
        items = self.store.wm_list_all(limit=self.working_limit)
        # Compute cross-session reference counts for the same (type, key).
        key_counts: Counter[tuple[str, str]] = Counter()
        for it in items:
            key_counts[(it.memory_type, it.key)] += 1
        for it in items:
            yield {
                "memory_id": _wm_id(it),
                "content": it.content,
                "references": key_counts[(it.memory_type, it.key)],
                "first_seen": it.created_at,
                "last_seen": it.updated_at,
                "metadata": dict(it.metadata),
                "session_id": it.session_id,
                "memory_type": it.memory_type,
                "key": it.key,
                "confidence": it.confidence,
            }

    # ── episodic ───────────────────────────────────────────────────────────

    def iter_episodic(self) -> Iterable[dict[str, Any]]:
        events = self.store.ee_list_all(limit=self.episodic_limit)
        # Legacy reference proxy: count events sharing 2+ entities. Used as
        # a fallback for events that haven't yet been touched via
        # ee_touch_access (access_count == 0).
        entity_index: dict[str, list[int]] = {}
        for idx, ev in enumerate(events):
            for ent in ev.entities or []:
                entity_index.setdefault(ent, []).append(idx)

        for idx, ev in enumerate(events):
            ents = ev.entities or []
            real_access = int(getattr(ev, "access_count", 0) or 0)
            if real_access > 0:
                # Add 1 because the engine treats "references" as a count
                # that includes the event itself; the proxy branch below
                # also seeds with 1.
                ref_count = real_access + 1
                references_source = "access_count"
            else:
                ref_count = 1
                if ents:
                    neighbors: set[int] = set()
                    for ent in ents:
                        for j in entity_index.get(ent, []):
                            if j != idx:
                                neighbors.add(j)
                    # Each neighbor sharing 2+ entities counts as a reference.
                    for j in neighbors:
                        other_ents = set(events[j].entities or [])
                        overlap = len(set(ents) & other_ents)
                        if overlap >= 2:
                            ref_count += 1
                references_source = "entity_overlap_proxy"

            yield {
                "memory_id": _ep_id(ev),
                "content": ev.summary,
                "references": ref_count,
                "references_source": references_source,
                "created_at": ev.ts,
                "metadata": dict(ev.detail),
                "entities": list(ents),
                # Episodic events have no explicit pin/static/importance;
                # default conservatively. ``importance`` defaults to 0.5
                # which keeps decay rules from firing prematurely.
                "is_pinned": False,
                "is_static": False,
                "importance": 0.5,
                # Quality score lives on the source chunk, not on the event;
                # leave None so the engine doesn't apply the quality gate.
                "quality_score": None,
            }


@dataclass
class MemoryStoreSink:
    """Write adapter that materialises promotion / decay decisions."""

    store: MemoryStore
    dry_run: bool = False
    actor: str = "promotion-engine"

    def insert_episodic(self, source_id: str, payload: dict[str, Any]) -> str:
        """Promote a working-memory item into an episodic event."""
        if self.dry_run:
            return f"dry-run:{source_id}"
        import uuid
        from datetime import datetime, timezone

        episode_id = self.store.get_or_create_session_episode(
            session_id=payload.get("session_id", "promotion"),
        ).episode_id
        ev = EpisodicEvent(
            event_id=f"ev_promoted_{uuid.uuid4().hex[:10]}",
            episode_id=episode_id,
            ts=datetime.now(timezone.utc).isoformat(),
            seq_no=0,
            event_type="promoted_from_working",
            actor=self.actor,
            summary=payload.get("content", ""),
            detail={
                "promotion": {
                    "from": "working",
                    "source_id": source_id,
                    "references": payload.get("references"),
                    "first_seen": payload.get("first_seen"),
                }
            },
            entities=[],
            session_id=payload.get("session_id"),
        )
        created = self.store.ee_append(ev)
        return _ep_id(created)

    def insert_durable(self, source_id: str, payload: dict[str, Any]) -> str:
        """Promote an episodic event (or anything else) into long-term memory.

        The new LTM record carries provenance back to the source via
        ``source_episode_ids`` and its category is set to the appropriate
        promotion lane so audit can trace which engine pass produced it.
        """
        if self.dry_run:
            return f"dry-run:{source_id}"
        import uuid

        from brain.memory.store import content_hash

        content = payload.get("content", "") or ""
        mem = LongTermMemory(
            memory_id=f"ltm_promoted_{uuid.uuid4().hex[:10]}",
            status="approved",
            category="promotion",
            content=content,
            content_hash=content_hash(content),
            importance=max(0.5, float(payload.get("importance", 0.5))),
            source_type="promotion_engine",
            source_episode_ids=[source_id] if source_id.startswith("ep:") else [],
            entities=list(payload.get("entities") or []),
            metadata={
                "promoted_from": source_id,
                "references": payload.get("references"),
                "quality_score": payload.get("quality_score"),
            },
        )
        added = self.store.ltm_add(mem, dedup=True)
        return _ltm_id(added)

    def mark_forgotten(self, source_id: str, reason: str) -> None:
        """Soft-forget the source memory.

        For LTM: ``ltm_forget``. For episodic: emit a forget marker into
        the episode (we don't physically delete; episodes are append-only)
        with detail explaining why. Working memory ids are no-ops in v1
        (the working tier expires naturally via ``expires_at``).
        """
        if self.dry_run:
            return
        if source_id.startswith("ltm:"):
            ltm_id = source_id[4:]
            self.store.ltm_forget(ltm_id, reason=reason)
        elif source_id.startswith("ep:"):
            import uuid
            from datetime import datetime, timezone

            ev_id = source_id[3:]
            existing = self.store.ee_get(ev_id)
            if existing is None:
                return
            marker = EpisodicEvent(
                event_id=f"ev_forgotten_{uuid.uuid4().hex[:10]}",
                episode_id=existing.episode_id,
                ts=datetime.now(timezone.utc).isoformat(),
                seq_no=0,
                event_type="forgotten",
                actor=self.actor,
                summary=f"Forgotten: {existing.summary[:120]}",
                detail={"reason": reason, "forgotten_event_id": ev_id},
                entities=[],
                session_id=existing.session_id,
            )
            self.store.ee_append(marker)
        # else: working memory or unknown prefix — no-op.


# ── id helpers ──────────────────────────────────────────────────────────────


def _wm_id(item: WorkingMemoryItem) -> str:
    return f"wm:{item.session_id}:{item.memory_type}:{item.key}"


def _ep_id(ev: EpisodicEvent) -> str:
    return f"ep:{ev.event_id}"


def _ltm_id(mem: LongTermMemory) -> str:
    return f"ltm:{mem.memory_id}"
