"""Tests for compression metrics aggregation + router recording."""

from __future__ import annotations

import json

from brain.kernel.compression import (
    CompressionMetrics,
    ContentCompressionRouter,
    ReversibleStore,
    RouterConfig,
    StrategyStat,
)


class TestCompressionMetrics:
    def test_record_and_snapshot(self):
        m = CompressionMetrics()
        m.record(strategy="json_crush", tokens_before=1000, tokens_after=100)
        m.record(strategy="json_crush", tokens_before=500, tokens_after=50)
        snap = m.snapshot()
        assert snap["json_crush"].count == 2
        assert snap["json_crush"].tokens_before == 1500
        assert snap["json_crush"].tokens_saved == 1350

    def test_avg_ratio(self):
        s = StrategyStat(count=1, tokens_before=1000, tokens_after=250)
        assert s.tokens_saved == 750
        assert s.avg_ratio == 0.75

    def test_avg_ratio_zero_safe(self):
        assert StrategyStat(count=0, tokens_before=0, tokens_after=0).avg_ratio == 0.0

    def test_totals_aggregate_across_strategies(self):
        m = CompressionMetrics()
        m.record(strategy="json_crush", tokens_before=1000, tokens_after=100)
        m.record(strategy="log_crush", tokens_before=2000, tokens_after=200)
        totals = m.totals
        assert totals.count == 2
        assert totals.tokens_before == 3000
        assert totals.tokens_saved == 2700

    def test_reset(self):
        m = CompressionMetrics()
        m.record(strategy="json_crush", tokens_before=100, tokens_after=10)
        m.reset()
        assert m.snapshot() == {}
        assert m.totals.count == 0

    def test_snapshot_is_sorted(self):
        m = CompressionMetrics()
        m.record(strategy="zlog", tokens_before=10, tokens_after=1)
        m.record(strategy="ajson", tokens_before=10, tokens_after=1)
        assert list(m.snapshot()) == ["ajson", "zlog"]


class TestRouterRecording:
    def _router(self):
        metrics = CompressionMetrics()
        router = ContentCompressionRouter(
            RouterConfig(min_chars=200),
            store=ReversibleStore(),
            metrics=metrics,
        )
        return router, metrics

    def test_records_successful_compression(self):
        router, metrics = self._router()
        content = json.dumps([{"id": i, "status": "ok"} for i in range(300)])
        router.compress(content)
        snap = metrics.snapshot()
        assert "json_crush" in snap
        assert snap["json_crush"].count == 1
        assert snap["json_crush"].tokens_saved > 0

    def test_records_rejected_attempt_as_passthrough(self):
        # A high savings gate forces an attempted-but-declined outcome.
        metrics = CompressionMetrics()
        router = ContentCompressionRouter(
            RouterConfig(min_chars=10, min_savings_ratio=0.999),
            store=ReversibleStore(),
            metrics=metrics,
        )
        content = "\n".join([f"INFO {i}" for i in range(300)] + ["ERROR x"])
        router.compress(content)
        snap = metrics.snapshot()
        assert snap["passthrough"].count == 1
        assert snap["passthrough"].tokens_saved == 0  # no savings delivered

    def test_does_not_double_count_cache_hits(self):
        router, metrics = self._router()
        content = json.dumps([{"id": i, "status": "ok"} for i in range(300)])
        router.compress(content)
        router.compress(content)  # served from cache — must not re-record
        assert metrics.totals.count == 1

    def test_below_threshold_is_not_recorded(self):
        router, metrics = self._router()
        router.compress("too small to bother")  # < min_chars
        assert metrics.totals.count == 0
