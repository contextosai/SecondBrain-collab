"""Governed sleep-time pass for durable background sessions.

The sleep-time lane converts recent raw history into reusable future context
without mutating durable memory directly. It runs as a background session,
produces explicit checkpoints, and writes candidate durable memories into the
review queue for operator approval.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from brain.chat.session_store import SessionStore
from brain.institutional import MemoryWriteItem, MemoryWriteProposal
from brain.memory import MemoryConsolidator, MemoryPolicy, MemoryReviewQueueStore, MemoryStore

if TYPE_CHECKING:
    from brain.background_sessions.models import BackgroundSessionRecord
    from brain.serve.services import ServeServices


@dataclass(frozen=True)
class SleepTimeResult:
    reflection_summary: str
    reflection_context: dict[str, Any]
    synthesis: dict[str, Any]
    proposal_id: str | None
    proposal_summary: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "reflection_summary": self.reflection_summary,
            "reflection_context": dict(self.reflection_context),
            "synthesis": dict(self.synthesis),
            "proposal_id": self.proposal_id,
            "proposal_summary": self.proposal_summary,
        }


def is_sleep_time_session(record: "BackgroundSessionRecord") -> bool:
    metadata = dict(record.metadata or {})
    if bool(metadata.get("sleep_time")):
        return True
    scout_kind = str(metadata.get("scout_kind") or "").strip().lower().replace("-", "_")
    return scout_kind == "sleep_time"


def run_sleep_time_pass(
    *,
    record: "BackgroundSessionRecord",
    services: "ServeServices",
) -> SleepTimeResult:
    settings = services.settings
    session_store = SessionStore(services.event_log)
    memory_store = MemoryStore(settings.paths.db_path, event_log=services.event_log)
    review_store = MemoryReviewQueueStore(settings.paths.db_path, event_log=services.event_log)
    consolidator = MemoryConsolidator(
        memory_store,
        policy=MemoryPolicy(settings.memory),
    )

    metadata = dict(record.metadata or {})
    lookback_days = max(1, _coerce_int(metadata.get("sleep_time_lookback_days"), default=30))
    min_repeats = max(2, _coerce_int(metadata.get("sleep_time_min_repeats"), default=2))
    max_items = max(1, _coerce_int(metadata.get("sleep_time_max_items"), default=8))

    reflection_context = _build_reflection_context(
        record=record,
        session_store=session_store,
        memory_store=memory_store,
        review_store=review_store,
        lookback_days=lookback_days,
        min_repeats=min_repeats,
    )
    reflection_summary = _summarize_reflection(reflection_context)

    synthesis = consolidator.synthesize_long_term(
        lookback_days=lookback_days,
        min_repeats=min_repeats,
        dry_run=True,
    )
    synthesis_payload = synthesis.to_dict()

    proposal = _enqueue_review_proposal(
        record=record,
        review_store=review_store,
        synthesis=synthesis_payload,
        max_items=max_items,
        lookback_days=lookback_days,
        min_repeats=min_repeats,
        reflection_summary=reflection_summary,
    )

    if proposal is None:
        proposal_summary = "No new governed memory proposals were generated."
        proposal_id = None
    else:
        proposal_id = proposal.proposal_id
        proposal_summary = (
            f"Queued {len(proposal.items)} governed memory proposal(s) for review "
            f"under {proposal.proposal_id}."
        )

    return SleepTimeResult(
        reflection_summary=reflection_summary,
        reflection_context=reflection_context,
        synthesis=synthesis_payload,
        proposal_id=proposal_id,
        proposal_summary=proposal_summary,
    )


def _coerce_int(value: Any, *, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _build_reflection_context(
    *,
    record: "BackgroundSessionRecord",
    session_store: SessionStore,
    memory_store: MemoryStore,
    review_store: MemoryReviewQueueStore,
    lookback_days: int,
    min_repeats: int,
) -> dict[str, Any]:
    recent_sessions = [
        row.to_dict()
        for row in session_store.list_session_overviews(limit=6, max_chars=120)
        if row.metadata.session_id != record.session_id
    ][:5]
    pending_reviews = review_store.list(status="pending_review", limit=50)
    stats = memory_store.stats()
    recent_titles = [
        (str(row.get("title") or "").strip() or str(row.get("session_id") or ""))
        for row in recent_sessions
    ]
    return {
        "background_session_id": record.session_id,
        "automation_id": record.metadata.get("automation_id"),
        "lookback_days": lookback_days,
        "min_repeats": min_repeats,
        "recent_session_count": len(recent_sessions),
        "recent_session_titles": recent_titles,
        "pending_review_count": len(pending_reviews),
        "memory_stats": stats,
    }


def _summarize_reflection(ctx: dict[str, Any]) -> str:
    stats = ctx.get("memory_stats") if isinstance(ctx.get("memory_stats"), dict) else {}
    ltm_total = int(stats.get("ltm_total") or 0)
    episode_count = int(stats.get("episode_count") or 0)
    pending_review_count = int(ctx.get("pending_review_count") or 0)
    recent_session_count = int(ctx.get("recent_session_count") or 0)
    return (
        "Sleep-time reflection scanned "
        f"{recent_session_count} recent session(s), {episode_count} episode(s), "
        f"and {ltm_total} durable memory record(s); "
        f"{pending_review_count} review item(s) were already pending."
    )


def _proposal_signature(items: list[dict[str, Any]]) -> str:
    encoded = json.dumps(items, ensure_ascii=True, sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _proposal_task_scope(record: "BackgroundSessionRecord") -> str:
    metadata = dict(record.metadata or {})
    automation_id = str(metadata.get("automation_id") or "").strip()
    if automation_id:
        return automation_id
    task_id = str(metadata.get("task_id") or "").strip()
    if task_id:
        return task_id
    return record.session_id


def _candidate_to_item(candidate: dict[str, Any]) -> MemoryWriteItem | None:
    statement = str(candidate.get("content") or "").strip()
    if not statement:
        return None
    category = str(candidate.get("category") or "fact").strip() or "fact"
    provenance = [
        f"episode:{episode_id}"
        for episode_id in candidate.get("source_episode_ids", [])
        if str(episode_id).strip()
    ]
    entities = [
        str(entity).strip() for entity in candidate.get("entities", []) if str(entity).strip()
    ]
    if entities:
        provenance.extend(f"entity:{entity}" for entity in entities[:5])
    ttl = "P365D" if category in {"preference", "procedure", "tool_habit"} else "P180D"
    return MemoryWriteItem(
        statement=statement,
        memory_type=category,
        confidence=max(0.0, min(1.0, float(candidate.get("confidence") or 0.0))),
        ttl=ttl,
        provenance=provenance,
        scope="long_term",
        requires_user_approval=True,
    )


def _enqueue_review_proposal(
    *,
    record: "BackgroundSessionRecord",
    review_store: MemoryReviewQueueStore,
    synthesis: dict[str, Any],
    max_items: int,
    lookback_days: int,
    min_repeats: int,
    reflection_summary: str,
) -> Any | None:
    proposed = synthesis.get("proposed")
    if not isinstance(proposed, list):
        return None
    items = []
    normalized_candidates: list[dict[str, Any]] = []
    for raw in proposed:
        if not isinstance(raw, dict):
            continue
        item = _candidate_to_item(raw)
        if item is None:
            continue
        items.append(item)
        normalized_candidates.append(raw)
        if len(items) >= max_items:
            break
    if not items:
        return None

    signature = _proposal_signature(
        [
            {
                "statement": item.statement,
                "memory_type": item.memory_type,
                "confidence": round(float(item.confidence), 6),
                "ttl": item.ttl,
                "provenance": list(item.provenance),
            }
            for item in items
        ]
    )
    task_scope = _proposal_task_scope(record)
    existing = review_store.list(task_id=task_scope, status="pending_review", limit=25)
    for row in existing:
        if str(row.metadata.get("proposal_signature") or "") == signature:
            return row

    proposal = MemoryWriteProposal(task_id=task_scope, items=items)
    metadata = {
        "source": "sleep_time",
        "background_session_id": record.session_id,
        "automation_id": record.metadata.get("automation_id"),
        "proposal_signature": signature,
        "lookback_days": lookback_days,
        "min_repeats": min_repeats,
        "candidate_count": len(normalized_candidates),
        "reflection_summary": reflection_summary,
    }
    return review_store.enqueue(
        proposal,
        source_run_id=record.session_id,
        surface="sleep_time",
        metadata=metadata,
    )
