"""Pattern surface — synthesize_dry must NOT write back to the chitta store."""

from __future__ import annotations

from datetime import datetime, timezone

from brain.antahkarana.chitta.models import ChittaMemory
from brain.brief.pattern import surface_pattern


class _FakeChittaStore:
    def __init__(self, memories: list[ChittaMemory]) -> None:
        self._memories = memories
        self.store_calls = 0
        self.add_calls = 0

    def recall(self, query: str = "", store_types=None, top_k: int = 100, **_kw):
        return list(self._memories)

    def store(self, *args, **kwargs):  # pragma: no cover - guarded by assertion
        self.store_calls += 1
        return "should-not-happen"

    def add(self, *args, **kwargs):  # pragma: no cover - guarded by assertion
        self.add_calls += 1
        return "should-not-happen"


def _mem(content: str, importance: float = 0.6) -> ChittaMemory:
    now = datetime.now(timezone.utc)
    return ChittaMemory(
        id=f"m{abs(hash(content)) % 10_000_000}",
        content=content,
        store_type="semantic",
        importance=importance,
        created_at=now,
        updated_at=now,
    )


def test_surface_pattern_does_not_persist():
    memories = [
        _mem("project alpha launch plan platform"),
        _mem("alpha launch readiness platform review"),
        _mem("alpha platform launch debrief retro"),
        _mem("beta cohort onboarding kickoff"),
        _mem("beta cohort launch readiness report"),
        _mem("beta cohort metrics weekly"),
    ]
    store = _FakeChittaStore(memories)
    out = surface_pattern(chitta_store=store)
    assert store.store_calls == 0
    assert store.add_calls == 0
    assert isinstance(out.insights, list)
    assert all(isinstance(x, int) for x in out.cluster_sizes)
    assert all(isinstance(t, str) for t in out.sample_topics)


def test_surface_pattern_handles_no_memories():
    store = _FakeChittaStore([])
    out = surface_pattern(chitta_store=store)
    assert out.insights == []
    assert out.cluster_sizes == []
    assert store.store_calls == 0
