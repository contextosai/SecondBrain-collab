"""Exponential backoff retry policy for LLM providers."""

from __future__ import annotations

import random
import time
from dataclasses import dataclass
from typing import Any


@dataclass
class RetryPolicy:
    """Configurable retry policy with exponential backoff and jitter."""

    max_retries: int = 3
    base_delay: float = 1.0
    max_delay: float = 30.0
    jitter: float = 0.5
    retryable_status_codes: tuple[int, ...] = (429, 502, 503)

    def compute_delay(self, attempt: int) -> float:
        """Compute delay for the given attempt (0-indexed)."""
        delay = self.base_delay * (2**attempt)
        delay += random.uniform(0, self.jitter)
        return min(delay, self.max_delay)

    def should_retry(self, error: Exception, attempt: int) -> bool:
        """Check if the error is retryable and we have attempts left."""
        if attempt >= self.max_retries:
            return False
        return self._is_retryable(error)

    def _is_retryable(self, error: Exception) -> bool:
        """Determine if an error warrants a retry (not failover)."""
        # Check for status_code attribute (common on HTTP errors)
        status_code = getattr(error, "status_code", None)
        if status_code is not None and status_code in self.retryable_status_codes:
            return True
        # Check for retry_after attribute (RateLimitError)
        if hasattr(error, "retry_after"):
            return True
        # Check error class name for known transient types
        err_name = type(error).__name__
        if err_name in ("RateLimitError", "ProviderUnavailableError"):
            return True
        # Connection errors are retryable
        if isinstance(error, (ConnectionError, TimeoutError, OSError)):
            return True
        return False


def retry_with_backoff(
    fn: Any,
    *args: Any,
    policy: RetryPolicy | None = None,
    logger: Any = None,
    provider_name: str = "",
    **kwargs: Any,
) -> Any:
    """Execute fn with retry logic. Returns the result or raises the last error."""
    if policy is None:
        policy = RetryPolicy()

    last_error: Exception | None = None
    for attempt in range(policy.max_retries + 1):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            last_error = exc
            if not policy.should_retry(exc, attempt):
                raise
            delay = policy.compute_delay(attempt)
            # Use retry_after hint if available and larger
            retry_after = getattr(exc, "retry_after", None)
            if retry_after is not None:
                try:
                    delay = max(delay, float(retry_after))
                except (TypeError, ValueError):
                    pass
            if logger is not None:
                logger.info(
                    "Retry %d/%d for %s after %.1fs: %s",
                    attempt + 1,
                    policy.max_retries,
                    provider_name or "provider",
                    delay,
                    exc,
                )
            time.sleep(delay)

    if last_error is not None:
        raise last_error
    raise RuntimeError("retry_with_backoff: unreachable")
