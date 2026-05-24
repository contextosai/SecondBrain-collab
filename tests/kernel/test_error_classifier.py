"""Tests for brain.kernel.error_classifier."""

from __future__ import annotations

import pytest

from brain.kernel.error_classifier import (
    ClassificationRule,
    ClassifiedError,
    ErrorAction,
    ErrorClassifier,
    ErrorKind,
    default_classifier,
)
from brain.kernel.retry_policy import NormalizedModelError


# ---------------------------------------------------------------------------
# Construction / argument validation
# ---------------------------------------------------------------------------


class TestConstruction:
    def test_default_classifier_returns_singleton(self):
        a = default_classifier()
        b = default_classifier()
        assert a is b

    def test_classify_requires_exc_or_normalized(self):
        c = ErrorClassifier()
        with pytest.raises(ValueError):
            c.classify()

    def test_classify_from_exc_only(self):
        c = ErrorClassifier()
        result = c.classify(TimeoutError("read timeout"))
        assert result.kind == ErrorKind.TIMEOUT
        assert result.message  # message is filled in


# ---------------------------------------------------------------------------
# Built-in rules — kind & action mapping
# ---------------------------------------------------------------------------


class TestBuiltInRules:
    def setup_method(self):
        self.c = ErrorClassifier()

    def _classify(self, exc=None, **kwargs):
        norm = NormalizedModelError(**kwargs) if kwargs else None
        return self.c.classify(exc, normalized=norm)

    # Budget / credit
    def test_budget_exhausted_message(self):
        r = self._classify(message="Your credit balance is too low to make a request.")
        assert r.kind == ErrorKind.BUDGET_EXHAUSTED
        assert r.action == ErrorAction.FALLBACK_PROVIDER
        assert r.retriable is False

    def test_quota_exceeded_message(self):
        r = self._classify(message="Quota exceeded for the day.")
        assert r.kind == ErrorKind.BUDGET_EXHAUSTED

    # Content filter
    def test_content_filter_message(self):
        r = self._classify(message="Request was blocked by safety filter.")
        assert r.kind == ErrorKind.CONTENT_FILTER
        assert r.action == ErrorAction.REQUIRE_APPROVAL

    def test_harm_category_message(self):
        r = self._classify(message="Response violates harm_category=HATE.")
        assert r.kind == ErrorKind.CONTENT_FILTER

    # Refusal
    def test_refusal_by_error_code(self):
        r = self._classify(error_code="refusal", message="model refused")
        assert r.kind == ErrorKind.REFUSAL
        assert r.action == ErrorAction.REQUIRE_APPROVAL

    def test_refusal_by_message(self):
        r = self._classify(message="I cannot help with that.")
        assert r.kind == ErrorKind.REFUSAL

    # Auth
    def test_auth_401(self):
        r = self._classify(status_code=401, message="Unauthorized")
        assert r.kind == ErrorKind.AUTH
        assert r.action == ErrorAction.FAIL_FAST

    def test_auth_403(self):
        r = self._classify(status_code=403)
        assert r.kind == ErrorKind.AUTH

    def test_auth_invalid_api_key_message(self):
        r = self._classify(message="Invalid API key provided")
        assert r.kind == ErrorKind.AUTH

    def test_auth_exception_name(self):
        class AuthenticationError(Exception):
            pass

        r = self.c.classify(AuthenticationError("bad token"))
        assert r.kind == ErrorKind.AUTH

    # Rate-limited
    def test_rate_limited_status(self):
        r = self._classify(status_code=429)
        assert r.kind == ErrorKind.RATE_LIMITED
        assert r.action == ErrorAction.RETRY_WITH_BACKOFF
        assert r.retriable is True

    def test_rate_limited_message(self):
        r = self._classify(message="Rate limit reached for gpt-4o")
        assert r.kind == ErrorKind.RATE_LIMITED

    def test_rate_limited_exception_name(self):
        class RateLimitError(Exception):
            pass

        r = self.c.classify(RateLimitError("slow down"))
        assert r.kind == ErrorKind.RATE_LIMITED

    # Timeout
    def test_timeout_flag(self):
        r = self._classify(is_timeout=True)
        assert r.kind == ErrorKind.TIMEOUT
        assert r.action == ErrorAction.RETRY_WITH_BACKOFF

    def test_timeout_status_408(self):
        r = self._classify(status_code=408)
        assert r.kind == ErrorKind.TIMEOUT

    def test_timeout_exception_type(self):
        r = self.c.classify(TimeoutError("read timed out"))
        assert r.kind == ErrorKind.TIMEOUT

    # Transient network
    def test_network_flag(self):
        r = self._classify(is_network_error=True)
        assert r.kind == ErrorKind.TRANSIENT_NETWORK
        assert r.action == ErrorAction.RETRY_WITH_BACKOFF

    def test_network_exception_name(self):
        class ConnectionResetError(Exception):
            pass

        r = self.c.classify(ConnectionResetError("peer closed"))
        assert r.kind == ErrorKind.TRANSIENT_NETWORK

    # Server 5xx
    def test_server_500(self):
        r = self._classify(status_code=500)
        assert r.kind == ErrorKind.SERVER
        assert r.action == ErrorAction.RETRY_WITH_BACKOFF

    def test_server_502(self):
        r = self._classify(status_code=502)
        assert r.kind == ErrorKind.SERVER

    def test_server_503(self):
        r = self._classify(status_code=503)
        assert r.kind == ErrorKind.SERVER

    # Validation
    def test_validation_400(self):
        r = self._classify(status_code=400, message="Bad request")
        assert r.kind == ErrorKind.VALIDATION
        assert r.action == ErrorAction.FAIL_FAST

    def test_validation_422(self):
        r = self._classify(status_code=422)
        assert r.kind == ErrorKind.VALIDATION

    def test_validation_message(self):
        r = self._classify(message="Field required: 'model'")
        assert r.kind == ErrorKind.VALIDATION

    # Unknown
    def test_unknown_falls_through(self):
        r = self._classify(message="Some weird error nobody handles")
        assert r.kind == ErrorKind.UNKNOWN
        assert r.action == ErrorAction.FAIL_FAST


# ---------------------------------------------------------------------------
# Rule precedence
# ---------------------------------------------------------------------------


class TestRulePrecedence:
    def test_budget_beats_auth_on_message(self):
        # Some providers wrap a billing error as a 403; budget rule
        # comes first because it's the more actionable signal.
        c = ErrorClassifier()
        r = c.classify(
            normalized=NormalizedModelError(
                status_code=403,
                message="Credit balance is too low.",
            )
        )
        assert r.kind == ErrorKind.BUDGET_EXHAUSTED

    def test_content_filter_beats_validation_on_message(self):
        c = ErrorClassifier()
        r = c.classify(
            normalized=NormalizedModelError(
                status_code=400,
                message="Blocked by content filter.",
            )
        )
        assert r.kind == ErrorKind.CONTENT_FILTER


# ---------------------------------------------------------------------------
# Custom rule registration
# ---------------------------------------------------------------------------


class TestCustomRules:
    def test_register_prepends_by_default(self):
        c = ErrorClassifier()

        def m(exc, n):
            return n.status_code == 429

        c.register(
            ClassificationRule(
                name="my_429_is_fatal",
                kind=ErrorKind.AUTH,
                action=ErrorAction.FAIL_FAST,
                match=m,
            )
        )
        r = c.classify(normalized=NormalizedModelError(status_code=429))
        assert r.rule_name == "my_429_is_fatal"
        assert r.kind == ErrorKind.AUTH
        assert r.action == ErrorAction.FAIL_FAST

    def test_register_append_lets_builtin_win(self):
        c = ErrorClassifier()
        c.register(
            ClassificationRule(
                name="last_resort",
                kind=ErrorKind.AUTH,
                action=ErrorAction.FAIL_FAST,
                match=lambda exc, n: n.status_code == 429,
            ),
            prepend=False,
        )
        r = c.classify(normalized=NormalizedModelError(status_code=429))
        assert r.kind == ErrorKind.RATE_LIMITED

    def test_raising_match_fn_is_skipped(self):
        c = ErrorClassifier()

        def bad_match(_exc, _n):
            raise RuntimeError("nope")

        c.register(
            ClassificationRule(
                name="buggy",
                kind=ErrorKind.AUTH,
                action=ErrorAction.FAIL_FAST,
                match=bad_match,
            )
        )
        # Built-in rule still matches; buggy rule is silently skipped.
        r = c.classify(normalized=NormalizedModelError(status_code=429))
        assert r.kind == ErrorKind.RATE_LIMITED

    def test_classifier_carries_normalized_through(self):
        c = ErrorClassifier()
        norm = NormalizedModelError(status_code=429, retry_after=4.0, request_id="req-1")
        r = c.classify(normalized=norm)
        assert r.normalized is norm
        assert r.normalized.retry_after == 4.0
        assert r.normalized.request_id == "req-1"


# ---------------------------------------------------------------------------
# ClassifiedError convenience
# ---------------------------------------------------------------------------


class TestClassifiedError:
    def test_retriable_property(self):
        norm = NormalizedModelError()
        assert (
            ClassifiedError(
                kind=ErrorKind.RATE_LIMITED,
                action=ErrorAction.RETRY_WITH_BACKOFF,
                normalized=norm,
            ).retriable
            is True
        )
        assert (
            ClassifiedError(
                kind=ErrorKind.AUTH,
                action=ErrorAction.FAIL_FAST,
                normalized=norm,
            ).retriable
            is False
        )
        assert (
            ClassifiedError(
                kind=ErrorKind.SERVER,
                action=ErrorAction.RETRY,
                normalized=norm,
            ).retriable
            is True
        )
