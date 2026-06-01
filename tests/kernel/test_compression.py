"""Tests for content-aware, reversible payload compression.

Covers the four layers — reversible store, content detection, per-type
compressors, and the router — plus the two invariants that make the whole
feature safe to ship: high-signal content is never dropped, and every lossy
reduction is reversible.
"""

from __future__ import annotations

import json

import pytest

from brain.kernel.compression import (
    CompressionResult,
    ContentCompressionRouter,
    ContentType,
    ReversibleStore,
    RouterConfig,
    compress_content,
    detect_content_type,
    extract_restore_hashes,
    make_restore_marker,
)
from brain.kernel.compression.adaptive import compute_optimal_k, count_unique_simhash
from brain.kernel.compression.compressors import (
    compress_json_array,
    compress_logs,
    compress_plain_text,
    compress_search_results,
)


# ─── reversible store ─────────────────────────────────────────────────────


class TestReversibleStore:
    def test_stash_and_retrieve_roundtrip(self):
        store = ReversibleStore()
        h = store.stash("the original payload")
        assert len(h) == 12
        assert store.retrieve(h) == "the original payload"

    def test_stash_is_idempotent_by_content(self):
        store = ReversibleStore()
        a = store.stash("same bytes")
        b = store.stash("same bytes")
        assert a == b
        assert len(store) == 1

    def test_retrieve_unknown_hash_returns_none(self):
        assert ReversibleStore().retrieve("0123456789ab") is None

    def test_retrieve_via_marker(self):
        store = ReversibleStore()
        h = store.stash("payload")
        marker = make_restore_marker(h, "12 rows omitted")
        assert store.retrieve(marker) == "payload"

    def test_expired_entry_is_a_miss(self):
        store = ReversibleStore(ttl_seconds=0.01)
        h = store.stash("ephemeral")
        import time

        time.sleep(0.02)
        assert store.retrieve(h) is None

    def test_stash_rejects_non_string(self):
        with pytest.raises(TypeError):
            ReversibleStore().stash({"not": "a string"})  # type: ignore[arg-type]

    def test_stats_track_hits_and_misses(self):
        store = ReversibleStore()
        h = store.stash("x")
        store.retrieve(h)
        store.retrieve("ffffffffffff")
        stats = store.stats
        assert stats["hit_count"] == 1
        assert stats["miss_count"] == 1


class TestRestoreMarker:
    def test_marker_is_single_line(self):
        marker = make_restore_marker("abcdef012345", "note with\nnewline")
        assert "\n" not in marker

    def test_marker_rejects_bad_hash(self):
        with pytest.raises(ValueError):
            make_restore_marker("not-hex!")

    def test_extract_finds_all_distinct_hashes(self):
        text = (
            f"a {make_restore_marker('aaaaaaaaaaaa')} "
            f"b {make_restore_marker('bbbbbbbbbbbb')} "
            f"a-again {make_restore_marker('aaaaaaaaaaaa')}"
        )
        assert extract_restore_hashes(text) == ["aaaaaaaaaaaa", "bbbbbbbbbbbb"]

    def test_extract_ignores_malformed_openers(self):
        assert extract_restore_hashes("<<restore:xyz>> <<restore:>> plain") == []


# ─── detection ────────────────────────────────────────────────────────────


class TestDetection:
    def test_json_array_of_records(self):
        d = detect_content_type('[{"a": 1}, {"a": 2}]')
        assert d.content_type is ContentType.JSON_ARRAY
        assert d.metadata["is_records"] is True

    def test_search_results(self):
        content = "\n".join(f"src/file{i}.py:{i}:    do()" for i in range(20))
        assert detect_content_type(content).content_type is ContentType.SEARCH_RESULTS

    def test_log_output(self):
        content = "\n".join(["INFO ok"] * 10 + ["ERROR something failed", "FATAL crash"])
        assert detect_content_type(content).content_type is ContentType.LOG_OUTPUT

    def test_git_diff(self):
        content = "diff --git a/x.py b/x.py\n@@ -1,3 +1,4 @@\n-old\n+new\n"
        assert detect_content_type(content).content_type is ContentType.GIT_DIFF

    def test_plain_text_fallback(self):
        assert detect_content_type("just some prose here").content_type is ContentType.PLAIN_TEXT

    def test_empty_is_plain_text(self):
        assert detect_content_type("   ").content_type is ContentType.PLAIN_TEXT


# ─── adaptive sizing ──────────────────────────────────────────────────────


class TestAdaptiveSizing:
    def test_small_input_keeps_all(self):
        assert compute_optimal_k(["a", "b", "c"]) == 3

    def test_near_duplicates_collapse_hard(self):
        items = ["the quick brown fox"] * 100
        assert compute_optimal_k(items) <= 5

    def test_diverse_input_keeps_more_than_duplicates(self):
        diverse = [f"unique sentence number {i} with words {i * 7}" for i in range(60)]
        dup = ["same thing repeated"] * 60
        assert compute_optimal_k(diverse) > compute_optimal_k(dup)

    def test_bias_scales_keep_count(self):
        items = [f"row {i} value {i % 5}" for i in range(80)]
        lo = compute_optimal_k(items, bias=0.5)
        hi = compute_optimal_k(items, bias=2.0)
        assert hi >= lo

    def test_count_unique_simhash(self):
        assert count_unique_simhash(["aaaa bbbb"] * 10) <= 2


# ─── per-type compressors ─────────────────────────────────────────────────


class TestJsonCompressor:
    def test_lossless_dedup_needs_no_marker(self):
        store = ReversibleStore()
        content = json.dumps([{"a": 1, "b": 2}] * 100)
        result = compress_json_array(content, store=store)
        assert result.strategy == "json_dedup"
        assert result.restore_hash is None  # fully lossless
        assert result.kept_units == 1

    def test_lossy_crush_is_reversible(self):
        store = ReversibleStore()
        rows = [{"id": i, "status": "ok"} for i in range(200)]
        content = json.dumps(rows)
        result = compress_json_array(content, store=store)
        assert result.strategy == "json_crush"
        assert store.retrieve(result.restore_hash) == content

    def test_anomalous_row_survives(self):
        store = ReversibleStore()
        rows = [{"id": i, "status": "ok"} for i in range(200)]
        rows[120] = {"id": 120, "status": "ERROR", "detail": "disk full"}
        result = compress_json_array(json.dumps(rows), store=store)
        assert "disk full" in result.compressed

    def test_small_array_passes_through(self):
        result = compress_json_array(json.dumps([{"a": 1}, {"a": 2}]), store=ReversibleStore())
        assert result.strategy == "passthrough"

    def test_non_json_passes_through(self):
        result = compress_json_array("not json at all", store=ReversibleStore())
        assert result.strategy == "passthrough"


class TestLogCompressor:
    def test_keeps_errors_and_drops_noise(self):
        store = ReversibleStore()
        lines = [f"INFO routine line {i}" for i in range(300)]
        lines.append("ERROR the build broke")
        result = compress_logs("\n".join(lines), store=store)
        assert result.strategy == "log_crush"
        assert "ERROR the build broke" in result.compressed
        assert result.kept_units < result.original_units

    def test_python_exception_line_survives(self):
        store = ReversibleStore()
        lines = [f"DEBUG step {i}" for i in range(300)]
        lines += [
            "Traceback (most recent call last)",
            '  File "x.py", line 9',
            "KeyError: 'missing'",
        ]
        result = compress_logs("\n".join(lines), store=store)
        assert "KeyError: 'missing'" in result.compressed

    def test_reversible(self):
        store = ReversibleStore()
        content = "\n".join([f"INFO {i}" for i in range(200)] + ["ERROR x"])
        result = compress_logs(content, store=store)
        assert store.retrieve(result.restore_hash) == content

    def test_short_log_passes_through(self):
        result = compress_logs("INFO a\nINFO b\nERROR c", store=ReversibleStore())
        assert result.strategy == "passthrough"


class TestSearchCompressor:
    def test_relevant_file_survives_volume(self):
        store = ReversibleStore()
        lines = [f"src/boilerplate{i}.py:{i}:    pass" for i in range(80)]
        lines.append("src/target.py:42:    raise ERROR boom")
        result = compress_search_results("\n".join(lines), store=store, query="boom")
        assert "src/target.py" in result.compressed

    def test_reversible(self):
        store = ReversibleStore()
        content = "\n".join(f"f{i}.py:{i}:hit" for i in range(60))
        result = compress_search_results(content, store=store)
        assert result.strategy == "search_crush"
        assert store.retrieve(result.restore_hash) == content

    def test_few_matches_pass_through(self):
        content = "\n".join(f"f{i}.py:{i}:hit" for i in range(5))
        result = compress_search_results(content, store=ReversibleStore())
        assert result.strategy == "passthrough"


class TestTextCompressor:
    def test_long_text_truncates_reversibly(self):
        store = ReversibleStore()
        content = "lorem ipsum dolor sit amet " * 1000
        result = compress_plain_text(content, store=store, max_chars=2000)
        assert result.strategy == "text_truncate"
        assert store.retrieve(result.restore_hash) == content

    def test_short_text_passes_through(self):
        result = compress_plain_text("short", store=ReversibleStore(), max_chars=2000)
        assert result.strategy == "passthrough"


# ─── router ───────────────────────────────────────────────────────────────


class TestRouter:
    def test_routes_json_to_crusher(self):
        router = ContentCompressionRouter()
        content = json.dumps([{"id": i, "status": "ok"} for i in range(300)])
        result = router.compress(content)
        assert result.content_type is ContentType.JSON_ARRAY
        assert result.tokens_after < result.tokens_before

    def test_savings_gate_rejects_marginal_wins(self):
        # A high min_savings_ratio means a small win is rejected and the
        # original is returned untouched.
        router = ContentCompressionRouter(RouterConfig(min_chars=10, min_savings_ratio=0.99))
        content = "\n".join([f"INFO {i}" for i in range(300)] + ["ERROR x"])
        result = router.compress(content)
        assert result.strategy == "passthrough"
        assert result.compressed == content

    def test_small_payload_passes_through(self):
        router = ContentCompressionRouter(RouterConfig(min_chars=600))
        result = router.compress("tiny payload")
        assert result.strategy == "passthrough"

    def test_result_is_a_compression_result(self):
        result = compress_content(json.dumps([{"id": i, "x": "y"} for i in range(300)]))
        assert isinstance(result, CompressionResult)
        assert 0.0 <= result.ratio <= 1.0

    def test_retrieve_through_router(self):
        store = ReversibleStore()
        router = ContentCompressionRouter(RouterConfig(min_chars=10), store=store)
        content = "\n".join([f"INFO line {i}" for i in range(400)] + ["ERROR boom"])
        result = router.compress(content)
        assert result.restore_hash is not None
        assert router.retrieve(result.restore_hash) == content

    def test_compressor_exception_is_contained(self, monkeypatch):
        # A broken compressor must fail visibly (skip + passthrough), never
        # corrupt the payload.
        router = ContentCompressionRouter(RouterConfig(min_chars=10))
        import brain.kernel.compression.router as router_mod

        def boom(*args, **kwargs):
            raise RuntimeError("compressor bug")

        monkeypatch.setattr(router_mod, "compress_logs", boom)
        content = "\n".join([f"INFO {i}" for i in range(300)] + ["ERROR x"])
        result = router.compress(content)
        assert result.strategy == "passthrough"
        assert result.compressed == content

    def test_cache_returns_same_result(self):
        router = ContentCompressionRouter(RouterConfig(min_chars=10))
        content = json.dumps([{"id": i, "status": "ok"} for i in range(300)])
        first = router.compress(content)
        second = router.compress(content)
        assert first.strategy == second.strategy
        assert first.compressed == second.compressed
