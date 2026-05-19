"""Tests for normalised retry policies."""

from __future__ import annotations

import asyncio

import pytest

from brain.kernel.retry_policy import (
    BackoffSettings,
    ModelRetryPolicy,
    NormalizedModelError,
    RetryDecision,
    policy_from_callable,
)


# ---------------------------------------------------------------------------
# BackoffSettings
# ---------------------------------------------------------------------------


def test_backoff_no_jitter_grows_exponentially():
    b = BackoffSettings(initial=0.5, multiplier=2.0, max_delay=10.0, jitter=False)
    assert b.delay_for(1) == 0.5
    assert b.delay_for(2) == 1.0
    assert b.delay_for(3) == 2.0
    assert b.delay_for(4) == 4.0


def test_backoff_caps_at_max_delay():
    b = BackoffSettings(initial=1.0, multiplier=10.0, max_delay=3.0, jitter=False)
    assert b.delay_for(5) == 3.0


def test_backoff_with_jitter_within_range():
    b = BackoffSettings(initial=2.0, multiplier=1.0, max_delay=2.0, jitter=True)
    for _ in range(20):
        d = b.delay_for(1)
        assert 0.0 <= d <= 2.0


def test_backoff_attempt_clamped_to_minimum_one():
    b = BackoffSettings(initial=1.0, multiplier=2.0, jitter=False)
    assert b.delay_for(0) == 1.0
    assert b.delay_for(-5) == 1.0


# ---------------------------------------------------------------------------
# ModelRetryPolicy
# ---------------------------------------------------------------------------


def _err(**kwargs) -> NormalizedModelError:
    return NormalizedModelError(**kwargs)


def test_retries_429_with_retry_after_hint():
    pol = ModelRetryPolicy(max_attempts=3)
    decision = pol.decide(_err(status_code=429, retry_after=1.5), attempt=1)
    assert decision.retry is True
    assert decision.delay == 1.5
    assert decision.reason == "retry_after_hint"


def test_retries_5xx_with_backoff():
    pol = ModelRetryPolicy(
        max_attempts=3,
        backoff=BackoffSettings(initial=0.25, multiplier=2.0, jitter=False),
    )
    decision = pol.decide(_err(status_code=503), attempt=2)
    assert decision.retry is True
    assert decision.delay == 0.5


def test_retries_network_and_timeout():
    pol = ModelRetryPolicy(backoff=BackoffSettings(initial=0.1, jitter=False))
    assert pol.decide(_err(is_network_error=True), 1).retry is True
    assert pol.decide(_err(is_timeout=True), 1).retry is True


def test_does_not_retry_4xx_auth_or_validation():
    pol = ModelRetryPolicy()
    for status in (400, 401, 403, 404, 422):
        decision = pol.decide(_err(status_code=status), 1)
        assert decision.retry is False
        assert decision.reason and str(status) in decision.reason


def test_does_not_retry_aborts():
    pol = ModelRetryPolicy()
    decision = pol.decide(_err(is_abort=True), 1)
    assert decision.retry is False
    assert decision.reason == "aborted"


def test_does_not_retry_after_max_attempts():
    pol = ModelRetryPolicy(max_attempts=2)
    decision = pol.decide(_err(status_code=503), attempt=2)
    assert decision.retry is False
    assert decision.reason == "max_attempts_reached"


def test_unknown_errors_not_retried():
    pol = ModelRetryPolicy()
    decision = pol.decide(_err(message="weird"), 1)
    assert decision.retry is False
    assert decision.reason == "non_retryable"


def test_retries_408_425_and_500_range():
    pol = ModelRetryPolicy()
    for status in (408, 425, 500, 501, 502, 503, 504, 599):
        assert pol.decide(_err(status_code=status), 1).retry is True


# ---------------------------------------------------------------------------
# RetryDecision factories
# ---------------------------------------------------------------------------


def test_retry_decision_factories():
    stop = RetryDecision.stop(reason="x")
    assert stop.retry is False
    assert stop.delay == 0.0
    go = RetryDecision.go(2.0, reason="y")
    assert go.retry is True
    assert go.delay == 2.0
    # Negative delays are clamped to 0.
    assert RetryDecision.go(-1.0).delay == 0.0


# ---------------------------------------------------------------------------
# policy_from_callable
# ---------------------------------------------------------------------------


def test_callable_policy_with_decision_return():
    def fn(error, attempt):
        return RetryDecision.go(0.0) if error.status_code == 599 else RetryDecision.stop()

    pol = policy_from_callable(fn)
    assert pol.decide(_err(status_code=599), 1).retry is True
    assert pol.decide(_err(status_code=400), 1).retry is False


def test_callable_policy_with_bool_return():
    pol = policy_from_callable(
        lambda e, a: e.is_network_error,
        backoff=BackoffSettings(initial=0.1, jitter=False),
    )
    decision = pol.decide(_err(is_network_error=True), 1)
    assert decision.retry is True
    assert decision.delay == 0.1
    assert pol.decide(_err(), 1).retry is False


@pytest.mark.asyncio
async def test_callable_policy_async():
    async def fn(error, attempt):
        await asyncio.sleep(0)
        return error.status_code == 503

    pol = policy_from_callable(fn, backoff=BackoffSettings(initial=0.25, jitter=False))
    assert (await pol.decide_async(_err(status_code=503), 1)).retry is True
    assert (await pol.decide_async(_err(status_code=400), 1)).retry is False


def test_callable_policy_sync_rejects_async_fn():
    async def fn(error, attempt):
        return True

    pol = policy_from_callable(fn)
    with pytest.raises(RuntimeError, match="async retry policy"):
        pol.decide(_err(), 1)


def test_callable_policy_rejects_garbage_return():
    pol = policy_from_callable(lambda e, a: "not a decision")
    with pytest.raises(TypeError):
        pol.decide(_err(), 1)
