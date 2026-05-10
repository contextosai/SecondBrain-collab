"""CompoundMemorySynthesizer.synthesize_dry must return clusters without persisting."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from brain.antahkarana.chitta.models import ChittaMemory
from brain.antahkarana.chitta.synthesis import CompoundMemorySynthesizer


class _FakeStore:
    def __init__(self, memories: list[ChittaMemory]) -> None:
        self._memories = memories
        self.store_calls = 0

    def recall(self, query: str = "", store_types=None, top_k: int = 100, **_kw):
        return list(self._memories)

    def store(self, *args, **kwargs):  # pragma: no cover - guarded
        self.store_calls += 1
        return "shouldnt-happen"


def _mem(content: str, *, importance: float = 0.6, age_days: int = 0) -> ChittaMemory:
    now = datetime.now(timezone.utc) - timedelta(days=age_days)
    return ChittaMemory(
        id=f"m{abs(hash((content, age_days))) % 10_000_000}",
        content=content,
        store_type="semantic",
        importance=importance,
        created_at=now,
        updated_at=now,
    )


def test_synthesize_dry_does_not_persist():
    memories = [
        _mem("project alpha launch plan platform"),
        _mem("alpha launch readiness platform review"),
        _mem("alpha platform launch debrief retro"),
    ]
    store = _FakeStore(memories)
    synth = CompoundMemorySynthesizer(min_cluster_size=2)
    insights, clusters = synth.synthesize_dry(store)
    assert store.store_calls == 0
    assert isinstance(insights, list)
    assert isinstance(clusters, list)
    if clusters:
        assert all(len(c) >= 2 for c in clusters)


def test_synthesize_dry_recency_filter_excludes_old_memories():
    fresh = [
        _mem("alpha launch readiness", age_days=1),
        _mem("alpha platform readiness", age_days=2),
        _mem("alpha rollout readiness", age_days=3),
    ]
    stale = [
        _mem("beta launch readiness", age_days=60),
        _mem("beta platform readiness", age_days=60),
        _mem("beta rollout readiness", age_days=60),
    ]
    store = _FakeStore(fresh + stale)
    synth = CompoundMemorySynthesizer(min_cluster_size=2)
    insights, clusters = synth.synthesize_dry(store, recency_window_days=7)
    flat = [m.content for c in clusters for m in c]
    assert all("alpha" in c for c in flat) or not flat
    assert not any("beta" in c for c in flat)
