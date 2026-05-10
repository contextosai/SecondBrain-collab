"""Tests for brain.providers.retry."""

from __future__ import annotations

import time
from unittest.mock import MagicMock

import pytest

from brain.providers.retry import RetryPolicy, retry_with_backoff


class TestRetryPolicy:
    def test_default_values(self):
        p = RetryPolicy()
        assert p.max_retries == 3
        assert p.base_delay == 1.0
        assert p.max_delay == 30.0
        assert p.jitter == 0.5

    def test_compute_delay_exponential(self):
        p = RetryPolicy(base_delay=1.0, jitter=0.0)
        assert p.compute_delay(0) == 1.0
        assert p.compute_delay(1) == 2.0
        assert p.compute_delay(2) == 4.0

    def test_compute_delay_capped(self):
        p = RetryPolicy(base_delay=1.0, max_delay=5.0, jitter=0.0)
        assert p.compute_delay(10) == 5.0

    def test_compute_delay_with_jitter(self):
        p = RetryPolicy(base_delay=1.0, jitter=1.0)
        delays = [p.compute_delay(0) for _ in range(20)]
        # All delays should be >= 1.0 (base) and <= 2.0 (base + jitter)
        assert all(1.0 <= d <= 2.0 for d in delays)

    def test_should_retry_within_limit(self):
        p = RetryPolicy(max_retries=3)
        err = type("RateLimitError", (Exception,), {})()
        assert p.should_retry(err, 0) is True
        assert p.should_retry(err, 2) is True
        assert p.should_retry(err, 3) is False

    def test_should_retry_rate_limit(self):
        p = RetryPolicy()
        err = type("RateLimitError", (Exception,), {"retry_after": 5})()
        assert p.should_retry(err, 0) is True

    def test_should_retry_status_code_429(self):
        p = RetryPolicy()
        err = Exception("rate limited")
        err.status_code = 429  # type: ignore[attr-defined]
        assert p.should_retry(err, 0) is True

    def test_should_retry_status_code_400(self):
        p = RetryPolicy()
        err = Exception("bad request")
        err.status_code = 400  # type: ignore[attr-defined]
        assert p.should_retry(err, 0) is False

    def test_should_retry_connection_error(self):
        p = RetryPolicy()
        assert p.should_retry(ConnectionError("reset"), 0) is True

    def test_should_retry_timeout(self):
        p = RetryPolicy()
        assert p.should_retry(TimeoutError("timed out"), 0) is True

    def test_should_retry_generic_exception(self):
        p = RetryPolicy()
        assert p.should_retry(ValueError("bad"), 0) is False


class TestRetryWithBackoff:
    def test_success_first_try(self):
        fn = MagicMock(return_value="ok")
        result = retry_with_backoff(fn, policy=RetryPolicy())
        assert result == "ok"
        assert fn.call_count == 1

    def test_success_after_retries(self):
        fn = MagicMock(side_effect=[ConnectionError("fail"), ConnectionError("fail"), "ok"])
        policy = RetryPolicy(max_retries=3, base_delay=0.01, jitter=0.0)
        result = retry_with_backoff(fn, policy=policy)
        assert result == "ok"
        assert fn.call_count == 3

    def test_exhausted_retries_raises(self):
        fn = MagicMock(side_effect=ConnectionError("fail"))
        policy = RetryPolicy(max_retries=2, base_delay=0.01, jitter=0.0)
        with pytest.raises(ConnectionError):
            retry_with_backoff(fn, policy=policy)
        assert fn.call_count == 3  # initial + 2 retries

    def test_non_retryable_raises_immediately(self):
        fn = MagicMock(side_effect=ValueError("bad"))
        policy = RetryPolicy(max_retries=3, base_delay=0.01)
        with pytest.raises(ValueError):
            retry_with_backoff(fn, policy=policy)
        assert fn.call_count == 1

    def test_retry_uses_delay(self):
        fn = MagicMock(side_effect=[ConnectionError("fail"), "ok"])
        policy = RetryPolicy(max_retries=2, base_delay=0.05, jitter=0.0)
        start = time.monotonic()
        retry_with_backoff(fn, policy=policy)
        elapsed = time.monotonic() - start
        assert elapsed >= 0.04  # at least ~50ms delay

    def test_retry_after_hint_respected(self):
        err = ConnectionError("fail")
        err.retry_after = 0.05  # type: ignore[attr-defined]
        fn = MagicMock(side_effect=[err, "ok"])
        policy = RetryPolicy(max_retries=2, base_delay=0.01, jitter=0.0)
        start = time.monotonic()
        retry_with_backoff(fn, policy=policy)
        elapsed = time.monotonic() - start
        assert elapsed >= 0.04  # retry_after > base_delay

    def test_logger_called(self):
        logger = MagicMock()
        fn = MagicMock(side_effect=[ConnectionError("fail"), "ok"])
        policy = RetryPolicy(max_retries=2, base_delay=0.01, jitter=0.0)
        retry_with_backoff(fn, policy=policy, logger=logger, provider_name="test")
        assert logger.info.call_count == 1
        call_args = logger.info.call_args[0]
        assert "Retry" in call_args[0]
