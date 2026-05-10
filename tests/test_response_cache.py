"""Tests for the two-tier LLM response cache."""

from __future__ import annotations

import time
from unittest.mock import MagicMock, patch

import pytest

from brain.cache.response_cache import ResponseCache

pytestmark = [pytest.mark.slow]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def cache(tmp_path):
    """ResponseCache backed by a temp directory (semantic tier disabled for speed)."""
    return ResponseCache(
        db_path=tmp_path / "test_cache.db",
        semantic_enabled=False,
    )


@pytest.fixture()
def messages():
    return [{"role": "user", "content": "What is the capital of France?"}]


@pytest.fixture()
def messages2():
    return [{"role": "user", "content": "Who invented the telephone?"}]


# ---------------------------------------------------------------------------
# Exact cache — basic get/put
# ---------------------------------------------------------------------------


class TestExactCache:
    def test_miss_returns_none(self, cache, messages):
        assert cache.get("gpt-4o", messages, tools=[]) is None

    def test_put_then_get(self, cache, messages):
        cache.put(
            "gpt-4o", messages, tools=[], result_text="Paris", input_tokens=10, output_tokens=5
        )
        hit = cache.get("gpt-4o", messages, tools=[])
        assert hit is not None
        assert hit.text == "Paris"
        assert hit.cache_tier == "exact"
        assert hit.similarity == 1.0

    def test_different_model_misses(self, cache, messages):
        cache.put("gpt-4o", messages, tools=[], result_text="Paris")
        assert cache.get("claude-sonnet-4-6", messages, tools=[]) is None

    def test_different_messages_misses(self, cache, messages, messages2):
        cache.put("gpt-4o", messages, tools=[], result_text="Paris")
        assert cache.get("gpt-4o", messages2, tools=[]) is None

    def test_hit_increments_count(self, cache, messages):
        cache.put("gpt-4o", messages, tools=[], result_text="Paris")
        cache.get("gpt-4o", messages, tools=[])
        cache.get("gpt-4o", messages, tools=[])
        conn = cache._get_conn()
        row = conn.execute("SELECT hit_count FROM response_cache").fetchone()
        assert row[0] == 2

    def test_expired_entry_not_returned(self, cache, messages):
        cache._exact_ttl_s = -1  # already expired
        cache.put("gpt-4o", messages, tools=[], result_text="Paris")
        assert cache.get("gpt-4o", messages, tools=[]) is None

    def test_tokens_and_cost_stored(self, cache, messages):
        cache.put(
            "gpt-4o",
            messages,
            tools=[],
            result_text="Paris",
            input_tokens=100,
            output_tokens=20,
            cost_usd=0.001,
        )
        hit = cache.get("gpt-4o", messages, tools=[])
        assert hit.input_tokens == 100
        assert hit.output_tokens == 20
        assert hit.cost_usd == 0.001


# ---------------------------------------------------------------------------
# Bypass conditions
# ---------------------------------------------------------------------------


class TestBypass:
    def test_tools_present_bypasses_cache(self, cache, messages):
        tools = [{"type": "function", "name": "search", "description": ""}]
        cache.put("gpt-4o", messages, tools=tools, result_text="Paris")
        assert cache.get("gpt-4o", messages, tools=tools) is None

    def test_long_history_bypasses_cache(self, cache):
        long_history = [{"role": "user", "content": f"msg{i}"} for i in range(10)]
        cache.put("gpt-4o", long_history, tools=[], result_text="answer")
        assert cache.get("gpt-4o", long_history, tools=[]) is None

    def test_force_refresh_bypasses(self, cache, messages):
        cache.put("gpt-4o", messages, tools=[], result_text="Paris")
        assert cache.get("gpt-4o", messages, tools=[], force_refresh=True) is None

    def test_empty_result_not_stored(self, cache, messages):
        cache.put("gpt-4o", messages, tools=[], result_text="")
        assert cache.get("gpt-4o", messages, tools=[]) is None


# ---------------------------------------------------------------------------
# Clear
# ---------------------------------------------------------------------------


class TestClear:
    def test_clear_all(self, cache, messages, messages2):
        cache.put("gpt-4o", messages, tools=[], result_text="Paris")
        cache.put("gpt-4o", messages2, tools=[], result_text="Bell")
        deleted = cache.clear(expired_only=False)
        assert deleted == 2
        assert cache.get("gpt-4o", messages, tools=[]) is None

    def test_clear_expired_only(self, cache, messages, messages2):
        cache.put("gpt-4o", messages, tools=[], result_text="Paris")  # live (default TTL)
        # Insert an already-expired entry directly
        conn = cache._get_conn()
        key = cache._cache_key("gpt-4o", messages2)
        conn.execute(
            "INSERT INTO response_cache (cache_key, model, result_json, created_at, ttl_s) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                key,
                "gpt-4o",
                '{"text":"Bell","input_tokens":0,"output_tokens":0,"cost_usd":0}',
                time.time() - 10,
                1,
            ),
        )
        conn.commit()
        deleted = cache.clear(expired_only=True)
        assert deleted == 1  # only the expired one
        assert cache.get("gpt-4o", messages, tools=[]) is not None  # live entry survives


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------


class TestStatus:
    def test_status_keys(self, cache):
        stats = cache.status()
        assert "exact_entries_total" in stats
        assert "exact_entries_alive" in stats
        assert "semantic_enabled" in stats
        assert stats["semantic_enabled"] is False

    def test_status_counts(self, cache, messages, messages2):
        cache.put("gpt-4o", messages, tools=[], result_text="Paris")
        cache.put("gpt-4o", messages2, tools=[], result_text="Bell")
        stats = cache.status()
        assert stats["exact_entries_total"] == 2
        assert stats["exact_entries_alive"] == 2


# ---------------------------------------------------------------------------
# Semantic tier (mocked embedding + Chroma)
# ---------------------------------------------------------------------------


class TestSemanticCache:
    def _make_cache(self, tmp_path) -> ResponseCache:
        return ResponseCache(
            db_path=tmp_path / "sem_cache.db",
            semantic_enabled=True,
            similarity_threshold=0.80,
            semantic_ttl_s=3600,
        )

    def test_semantic_hit_above_threshold(self, tmp_path):
        cache = self._make_cache(tmp_path)
        messages = [{"role": "user", "content": "What is the capital of France?"}]

        # Mock both embedding and Chroma
        mock_col = MagicMock()
        mock_col.query.return_value = {
            "distances": [[0.10]],  # similarity = 0.90 > 0.80
            "metadatas": [
                [
                    {
                        "exact_key": cache._cache_key("gpt-4o", messages),
                        "model": "gpt-4o",
                        "created_at": time.time(),
                        "cost_usd": 0.001,
                    }
                ]
            ],
        }
        mock_col.get.return_value = {"ids": []}

        with (
            patch.object(cache, "_get_chroma_collection", return_value=mock_col),
            patch.object(cache, "_get_embedding", return_value=[0.1] * 384),
        ):
            # First store via exact tier
            cache.put("gpt-4o", messages, tools=[], result_text="Paris")
            # Now query with a semantically similar message
            similar_messages = [{"role": "user", "content": "Capital city of France?"}]
            hit = cache.get("gpt-4o", similar_messages, tools=[])
            assert hit is not None
            assert hit.cache_tier == "semantic"
            assert hit.similarity == pytest.approx(0.90)

    def test_semantic_miss_below_threshold(self, tmp_path):
        cache = self._make_cache(tmp_path)
        messages = [{"role": "user", "content": "What is the capital of France?"}]

        mock_col = MagicMock()
        mock_col.query.return_value = {
            "distances": [[0.40]],  # similarity = 0.60 < 0.80
            "metadatas": [[{"exact_key": "somekey", "created_at": time.time()}]],
        }
        mock_col.get.return_value = {"ids": []}

        with (
            patch.object(cache, "_get_chroma_collection", return_value=mock_col),
            patch.object(cache, "_get_embedding", return_value=[0.1] * 384),
        ):
            hit = cache.get("gpt-4o", messages, tools=[])
            assert hit is None

    def test_semantic_expired_not_returned(self, tmp_path):
        cache = self._make_cache(tmp_path)
        messages = [{"role": "user", "content": "What is the capital of France?"}]

        old_ts = time.time() - 7200  # 2h ago, TTL is 1h
        mock_col = MagicMock()
        mock_col.query.return_value = {
            "distances": [[0.05]],  # high similarity
            "metadatas": [[{"exact_key": "somekey", "created_at": old_ts}]],
        }
        mock_col.get.return_value = {"ids": []}

        with (
            patch.object(cache, "_get_chroma_collection", return_value=mock_col),
            patch.object(cache, "_get_embedding", return_value=[0.1] * 384),
        ):
            hit = cache.get("gpt-4o", messages, tools=[])
            assert hit is None

    def test_embedding_failure_graceful(self, tmp_path):
        cache = self._make_cache(tmp_path)
        messages = [{"role": "user", "content": "test question"}]

        with patch.object(cache, "_get_embedding", return_value=None):
            # Should not raise — gracefully degrade to None
            hit = cache.get("gpt-4o", messages, tools=[])
            assert hit is None

    def test_chroma_unavailable_graceful(self, tmp_path):
        cache = self._make_cache(tmp_path)
        messages = [{"role": "user", "content": "test question"}]

        with patch.object(cache, "_get_chroma_collection", return_value=None):
            hit = cache.get("gpt-4o", messages, tools=[])
            assert hit is None


# ---------------------------------------------------------------------------
# Cache key determinism
# ---------------------------------------------------------------------------


class TestCacheKey:
    def test_key_deterministic(self):
        msgs = [{"role": "user", "content": "hello"}]
        k1 = ResponseCache._cache_key("model-x", msgs)
        k2 = ResponseCache._cache_key("model-x", msgs)
        assert k1 == k2

    def test_key_differs_by_model(self):
        msgs = [{"role": "user", "content": "hello"}]
        assert ResponseCache._cache_key("gpt-4o", msgs) != ResponseCache._cache_key(
            "claude-3", msgs
        )

    def test_key_is_hex_string(self):
        key = ResponseCache._cache_key("model", [{"role": "user", "content": "q"}])
        assert len(key) == 64
        assert all(c in "0123456789abcdef" for c in key)
