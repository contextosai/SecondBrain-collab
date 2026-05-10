"""Contradictions surface — surfaces records, not just the count."""

from __future__ import annotations

from typing import Any

from brain.brief.contradictions import surface_contradictions


class _StubMetrics:
    def __init__(self, top_tensions: list[dict[str, Any]]) -> None:
        self.top_tensions = top_tensions


class _StubHarness:
    def __init__(self, tensions: list[dict[str, Any]]) -> None:
        self._tensions = tensions

    def eval_contradictions(self) -> _StubMetrics:
        return _StubMetrics(self._tensions)


def test_surface_contradictions_exposes_records(monkeypatch):
    tensions = [
        {
            "description": "A claim conflicts with B",
            "severity": 0.8,
            "memory_a": "m1",
            "memory_b": "m2",
        },
        {"description": "C disagrees with D", "severity": 0.4, "memory_a": "m3", "memory_b": "m4"},
        {"description": "E contradicts F", "severity": 0.6, "memory_a": "m5", "memory_b": "m6"},
    ]

    import brain.brief.contradictions as mod

    monkeypatch.setattr(mod, "ChittaEvalHarness", lambda store: _StubHarness(tensions))
    out = surface_contradictions(chitta_store=object(), limit=5)
    assert len(out) == 3
    assert out[0].description == "A claim conflicts with B"
    assert out[0].severity == 0.8
    assert out[0].memory_a == "m1"


def test_surface_contradictions_respects_limit(monkeypatch):
    tensions = [
        {"description": f"t{i}", "severity": 0.1 * i, "memory_a": "a", "memory_b": "b"}
        for i in range(8)
    ]

    import brain.brief.contradictions as mod

    monkeypatch.setattr(mod, "ChittaEvalHarness", lambda store: _StubHarness(tensions))
    out = surface_contradictions(chitta_store=object(), limit=3)
    assert len(out) == 3


def test_surface_contradictions_returns_empty_on_failure(monkeypatch):
    class _BadHarness:
        def eval_contradictions(self):
            raise RuntimeError("db locked")

    import brain.brief.contradictions as mod

    monkeypatch.setattr(mod, "ChittaEvalHarness", lambda store: _BadHarness())
    assert surface_contradictions(chitta_store=object()) == []
