"""Normalised retry policy for provider calls.

Provider SDKs each raise their own exception hierarchy with their own
fields — Anthropic has ``anthropic.APIStatusError``, OpenAI has
``openai.APIError`` / ``RateLimitError``, Voyage and Cohere differ
again. A retry policy that hardcodes any of these is brittle.

This module gives you:

* :class:`NormalizedModelError` — a flat record of the *facts* a
  retry policy actually cares about (status code, error code,
  retry-after hint, network/timeout/abort flags). Adapters fill it in.
* :class:`BackoffSettings` — exponential backoff with optional jitter.
* :class:`RetryDecision` — the typed result of "should we retry, and
  if so, how long do we wait first?"
* :class:`ModelRetryPolicy` — a default policy that retries 5xx,
  429, and network/timeout errors with backoff; rejects 4xx (except
  408/429) and aborts.

You can either subclass :class:`ModelRetryPolicy` to add custom
behaviour or pass a callable to :func:`policy_from_callable` for
one-off policies.

Example::

    policy = ModelRetryPolicy(max_attempts=4, backoff=BackoffSettings(initial=0.5))
    decision = policy.decide(
        NormalizedModelError(status_code=429, retry_after=2.0),
        attempt=1,
    )
    if decision.retry:
        await asyncio.sleep(decision.delay)
"""

from __future__ import annotations

import inspect
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "BackoffSettings",
    "ModelRetryPolicy",
    "NormalizedModelError",
    "RetryDecision",
    "policy_from_callable",
]


@dataclass(frozen=True)
class NormalizedModelError:
    """Flattened facts about a provider error.

    Adapters extract these from the SDK-specific exception so the
    retry policy can stay provider-agnostic.
    """

    status_code: int | None = None
    error_code: str | None = None
    message: str | None = None
    retry_after: float | None = None
    is_abort: bool = False
    is_network_error: bool = False
    is_timeout: bool = False
    request_id: str | None = None


@dataclass
class BackoffSettings:
    """Exponential backoff with optional jitter."""

    initial: float = 0.5
    """Delay (s) before the first retry."""

    multiplier: float = 2.0
    """Multiplier applied per attempt."""

    max_delay: float = 30.0
    """Hard cap on a single delay."""

    jitter: bool = True
    """If True, randomise the delay between 0 and the computed value."""

    def delay_for(self, attempt: int) -> float:
        """Compute the delay before retry *attempt* (1-indexed)."""
        if attempt < 1:
            attempt = 1
        raw = self.initial * (self.multiplier ** (attempt - 1))
        capped = min(raw, self.max_delay)
        if not self.jitter:
            return capped
        return random.uniform(0.0, capped)


@dataclass
class RetryDecision:
    """Outcome of :meth:`ModelRetryPolicy.decide`."""

    retry: bool
    delay: float = 0.0
    reason: str | None = None

    @classmethod
    def stop(cls, reason: str | None = None) -> "RetryDecision":
        return cls(retry=False, delay=0.0, reason=reason)

    @classmethod
    def go(cls, delay: float, *, reason: str | None = None) -> "RetryDecision":
        return cls(retry=True, delay=max(0.0, delay), reason=reason)


# Status codes that are always worth retrying.
_RETRY_STATUS: frozenset[int] = frozenset({408, 425, 429, 500, 502, 503, 504})

# Status codes that are explicitly never worth retrying.
_NEVER_RETRY_STATUS: frozenset[int] = frozenset({400, 401, 403, 404, 405, 422})


@dataclass
class ModelRetryPolicy:
    """A reasonable default retry policy for model calls.

    Retries 5xx, 429, 408, 425, and network/timeout errors with
    exponential backoff. Honours a ``retry_after`` hint from the
    error when present. Never retries on abort, 4xx auth/validation
    errors, or after ``max_attempts`` attempts have been used.
    """

    max_attempts: int = 3
    """Total attempts including the first call (so ``max_attempts=3`` = 2 retries)."""

    backoff: BackoffSettings = field(default_factory=BackoffSettings)

    def decide(self, error: NormalizedModelError, attempt: int) -> RetryDecision:
        """Decide whether to retry after *error* on the *attempt*-th call."""
        if attempt >= self.max_attempts:
            return RetryDecision.stop(reason="max_attempts_reached")
        if error.is_abort:
            return RetryDecision.stop(reason="aborted")
        if error.status_code in _NEVER_RETRY_STATUS:
            return RetryDecision.stop(reason=f"status_{error.status_code}")
        if error.retry_after is not None and error.retry_after >= 0:
            return RetryDecision.go(error.retry_after, reason="retry_after_hint")
        if error.is_network_error or error.is_timeout:
            return RetryDecision.go(
                self.backoff.delay_for(attempt),
                reason="network_or_timeout",
            )
        if error.status_code is not None and error.status_code in _RETRY_STATUS:
            return RetryDecision.go(
                self.backoff.delay_for(attempt),
                reason=f"status_{error.status_code}",
            )
        if error.status_code is not None and 500 <= error.status_code < 600:
            return RetryDecision.go(
                self.backoff.delay_for(attempt),
                reason=f"status_{error.status_code}",
            )
        return RetryDecision.stop(reason="non_retryable")


CallablePolicy = Callable[
    [NormalizedModelError, int], "RetryDecision | bool | Awaitable[RetryDecision | bool]"
]


@dataclass
class _CallablePolicy:
    fn: CallablePolicy
    max_attempts: int = 3
    backoff: BackoffSettings = field(default_factory=BackoffSettings)

    async def decide_async(self, error: NormalizedModelError, attempt: int) -> RetryDecision:
        result = self.fn(error, attempt)
        if inspect.isawaitable(result):
            result = await result
        if isinstance(result, RetryDecision):
            return result
        if isinstance(result, bool):
            if not result:
                return RetryDecision.stop(reason="policy_rejected")
            return RetryDecision.go(self.backoff.delay_for(attempt), reason="policy_approved")
        raise TypeError(
            f"retry policy must return RetryDecision or bool; got {type(result).__name__}"
        )

    def decide(self, error: NormalizedModelError, attempt: int) -> RetryDecision:
        result = self.fn(error, attempt)
        if inspect.isawaitable(result):
            # Close the orphan coroutine so Python doesn't warn about it.
            getattr(result, "close", lambda: None)()
            raise RuntimeError(
                "async retry policy used via sync decide(); use decide_async() instead"
            )
        if isinstance(result, RetryDecision):
            return result
        if isinstance(result, bool):
            if not result:
                return RetryDecision.stop(reason="policy_rejected")
            return RetryDecision.go(self.backoff.delay_for(attempt), reason="policy_approved")
        raise TypeError(
            f"retry policy must return RetryDecision or bool; got {type(result).__name__}"
        )


def policy_from_callable(
    fn: CallablePolicy,
    *,
    max_attempts: int = 3,
    backoff: BackoffSettings | None = None,
) -> Any:
    """Wrap an ad-hoc callable as a retry policy.

    The callable receives ``(NormalizedModelError, attempt)`` and may
    return either a :class:`RetryDecision` or a bool (sync or async).
    """
    return _CallablePolicy(fn=fn, max_attempts=max_attempts, backoff=backoff or BackoffSettings())
