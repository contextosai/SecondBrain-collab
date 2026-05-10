"""Exponential backoff retry utility for agent operations."""

from __future__ import annotations

import random
import time
from dataclasses import dataclass
from typing import Callable, TypeVar

from brain.errors import RateLimitError

T = TypeVar("T")


@dataclass
class RetryConfig:
    """Configuration for retry behavior."""

    max_retries: int = 3
    base_delay: float = 1.0
    max_delay: float = 60.0
    exponential_base: float = 2.0
    jitter: bool = True

    def compute_delay(self, attempt: int) -> float:
        """Compute delay for a given attempt number (0-indexed)."""
        delay = self.base_delay * (self.exponential_base**attempt)
        delay = min(delay, self.max_delay)
        if self.jitter:
            delay = delay * (0.5 + random.random())
        return delay


def retry_with_backoff(
    fn: Callable[[], T],
    config: RetryConfig | None = None,
    retryable_exceptions: tuple[type[Exception], ...] = (Exception,),
    on_retry: Callable[[int, Exception, float], None] | None = None,
) -> T:
    """
    Execute a function with exponential backoff retry.

    Args:
        fn: Function to execute
        config: Retry configuration (uses defaults if None)
        retryable_exceptions: Tuple of exception types that trigger retry
        on_retry: Optional callback called on each retry with (attempt, exception, delay)

    Returns:
        Result of fn() on success

    Raises:
        The last exception if all retries fail
    """
    config = config or RetryConfig()
    last_exception: Exception | None = None

    for attempt in range(config.max_retries + 1):
        try:
            return fn()
        except retryable_exceptions as exc:
            last_exception = exc

            if attempt >= config.max_retries:
                raise

            # Check for rate limit with explicit retry_after
            delay = config.compute_delay(attempt)
            if isinstance(exc, RateLimitError) and exc.retry_after is not None:
                delay = max(delay, exc.retry_after)

            if on_retry:
                on_retry(attempt, exc, delay)

            time.sleep(delay)

    # Should not reach here, but satisfy type checker
    if last_exception:
        raise last_exception
    raise RuntimeError("Retry loop completed without result or exception")


class RetryState:
    """Tracks retry state across multiple operations."""

    def __init__(self, config: RetryConfig | None = None):
        self.config = config or RetryConfig()
        self.attempt_count = 0
        self.total_delay = 0.0
        self.last_exception: Exception | None = None

    def reset(self) -> None:
        """Reset retry state."""
        self.attempt_count = 0
        self.total_delay = 0.0
        self.last_exception = None

    def should_retry(self, exc: Exception) -> bool:
        """Check if we should retry after an exception."""
        self.last_exception = exc
        return self.attempt_count < self.config.max_retries

    def wait(self) -> float:
        """Wait for the backoff delay and return the delay used."""
        delay = self.config.compute_delay(self.attempt_count)
        if isinstance(self.last_exception, RateLimitError):
            if self.last_exception.retry_after is not None:
                delay = max(delay, self.last_exception.retry_after)
        time.sleep(delay)
        self.attempt_count += 1
        self.total_delay += delay
        return delay
