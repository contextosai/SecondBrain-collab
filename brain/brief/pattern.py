"""Surface compound patterns from recent Chitta memories."""

from __future__ import annotations

import logging
from typing import Any

from brain.brief.models import PatternResult

log = logging.getLogger(__name__)


def surface_pattern(
    *,
    chitta_store: Any,
    window_days: int = 7,
    provider: Any | None = None,
    min_cluster_size: int = 3,
) -> PatternResult:
    """Cluster recent memories and synthesise compound insights.

    Wraps ``CompoundMemorySynthesizer.synthesize_dry`` so the brief sees
    the insights and cluster shapes without persisting anything back to
    the chitta store.
    """
    try:
        from brain.antahkarana.chitta.synthesis import CompoundMemorySynthesizer
        from brain.antahkarana.utils.text_clustering import keywords as _keyword_set
    except Exception as exc:  # pragma: no cover - optional dep guard
        log.debug("synthesis unavailable: %s", exc)
        return PatternResult()

    synth = CompoundMemorySynthesizer(min_cluster_size=min_cluster_size)
    insights, clusters = synth.synthesize_dry(
        chitta_store,
        llm_provider=provider,
        recency_window_days=window_days,
    )

    sizes = [len(c) for c in clusters]
    topics: list[str] = []
    for cluster in clusters:
        joined = " ".join(m.content for m in cluster[:5])
        topics.extend(list(_keyword_set(joined))[:3])
    # Stable, de-duplicated topics
    seen: set[str] = set()
    deduped: list[str] = []
    for t in topics:
        if t not in seen:
            seen.add(t)
            deduped.append(t)

    return PatternResult(
        insights=insights[:5],
        cluster_sizes=sizes[:5],
        sample_topics=deduped[:8],
    )
