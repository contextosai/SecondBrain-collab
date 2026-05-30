"""Typed classification of provider / tool errors.

:mod:`brain.kernel.retry_policy` already gives adapters a flat
:class:`NormalizedModelError` and a retry decision. What's missing is
the *semantic kind* of the error and the broader *action* the runtime
should take — retrying is only one of several reasonable responses,
and the difference between "fall back to a cheaper provider" and
"escalate to the user for approval" is one a retry policy cannot
make.

:class:`ErrorClassifier` walks a small ordered rule list against an
incoming exception (and/or pre-normalised facts) and returns a
:class:`ClassifiedError` carrying:

* ``kind`` — one of :class:`ErrorKind` (rate_limited, auth, timeout,
  transient_network, validation, server, content_filter,
  budget_exhausted, refusal, unknown).
* ``action`` — recommended :class:`ErrorAction` (retry,
  retry_with_backoff, fallback_provider, require_approval,
  fail_fast).
* ``normalized`` — the underlying :class:`NormalizedModelError` so a
  retry policy can keep doing its job downstream.
* ``rule_name`` — which rule matched, useful for telemetry.

Adapters get a sensible set of defaults out of the box (HTTP-status
mapping, common exception-name fragments, common message hints).
Provider authors who hit something specific can plug in their own
rules at the top of the list via :meth:`ErrorClassifier.register`.

This module deliberately knows *nothing* about specific provider
SDKs — keeping it import-light keeps the dependency graph clean
and the rules easy to reason about.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Iterable

from brain.kernel.retry_policy import NormalizedModelError

__all__ = [
    "ClassifiedError",
    "ClassificationRule",
    "ErrorAction",
    "ErrorClassifier",
    "ErrorKind",
    "default_classifier",
]


# ---------------------------------------------------------------------------
# Kinds + actions
# ---------------------------------------------------------------------------


class ErrorKind(str, Enum):
    RATE_LIMITED = "rate_limited"
    AUTH = "auth"
    TIMEOUT = "timeout"
    TRANSIENT_NETWORK = "transient_network"
    VALIDATION = "validation"
    SERVER = "server"
    CONTENT_FILTER = "content_filter"
    BUDGET_EXHAUSTED = "budget_exhausted"
    REFUSAL = "refusal"
    # Wave 5B — tool-result failure kinds. These don't arise from provider
    # SDK exceptions but from *tool* outcomes; the typed-verdict compensation
    # dispatcher (brain.kernel.compensation) keys off them so each gets a
    # failure-specific next action instead of a blind retry.
    IDEMPOTENCY_CONFLICT = "idempotency_conflict"  # duplicate already processed upstream
    EVIDENCE_STALE = "evidence_stale"  # context snapshot contradicts current state
    POLICY_DENIED = "policy_denied"  # gateway/policy refused (distinct from auth)
    UNKNOWN = "unknown"


class ErrorAction(str, Enum):
    """Recommended runtime response to a classified error."""

    RETRY = "retry"
    """Immediately retry — no backoff, no provider change."""

    RETRY_WITH_BACKOFF = "retry_with_backoff"
    """Retry after a delay (policy decides the actual delay)."""

    FALLBACK_PROVIDER = "fallback_provider"
    """Stop retrying this provider; route the call elsewhere."""

    REQUIRE_APPROVAL = "require_approval"
    """Pause the run and surface to the user / approval registry."""

    FAIL_FAST = "fail_fast"
    """Stop the run; this is not recoverable by retrying."""


# ---------------------------------------------------------------------------
# Result
# ---------------------------------------------------------------------------


@dataclass(slots=True, frozen=True)
class ClassifiedError:
    """The outcome of classifying one error."""

    kind: ErrorKind
    action: ErrorAction
    normalized: NormalizedModelError
    rule_name: str = ""
    message: str = ""

    @property
    def retriable(self) -> bool:
        return self.action in (ErrorAction.RETRY, ErrorAction.RETRY_WITH_BACKOFF)


# ---------------------------------------------------------------------------
# Rule type
# ---------------------------------------------------------------------------


MatchFn = Callable[[BaseException | None, NormalizedModelError], bool]


@dataclass(slots=True, frozen=True)
class ClassificationRule:
    """A single matcher contributing to classification.

    Rules are evaluated in registration order; the first match wins.
    """

    name: str
    kind: ErrorKind
    action: ErrorAction
    match: MatchFn


# ---------------------------------------------------------------------------
# Helpers used by built-in rules
# ---------------------------------------------------------------------------


def _exc_type_name(exc: BaseException | None) -> str:
    if exc is None:
        return ""
    return type(exc).__name__.lower()


def _exc_message(exc: BaseException | None, normalized: NormalizedModelError) -> str:
    if normalized.message:
        return normalized.message.lower()
    if exc is None:
        return ""
    try:
        return str(exc).lower()
    except Exception:  # noqa: BLE001  # silent-ok: best-effort matcher
        return ""


def _status_in(normalized: NormalizedModelError, codes: Iterable[int]) -> bool:
    return normalized.status_code is not None and normalized.status_code in set(codes)


# ---------------------------------------------------------------------------
# Built-in rules
# ---------------------------------------------------------------------------


def _rule_budget_exhausted(exc, normalized) -> bool:
    msg = _exc_message(exc, normalized)
    return any(
        signal in msg
        for signal in (
            "budget exhausted",
            "credit balance is too low",
            "insufficient credit",
            "billing not configured",
            "quota exceeded",
        )
    )


def _rule_rate_limited(exc, normalized) -> bool:
    if _status_in(normalized, (429,)):
        return True
    name = _exc_type_name(exc)
    if "ratelimit" in name or "rate_limit" in name:
        return True
    msg = _exc_message(exc, normalized)
    return "rate limit" in msg or "too many requests" in msg


def _rule_auth(exc, normalized) -> bool:
    if _status_in(normalized, (401, 403)):
        return True
    name = _exc_type_name(exc)
    if "auth" in name or "permission" in name or "forbidden" in name:
        return True
    msg = _exc_message(exc, normalized)
    return any(
        signal in msg
        for signal in (
            "invalid api key",
            "authentication",
            "unauthorized",
            "forbidden",
            "permission denied",
        )
    )


def _rule_timeout(exc, normalized) -> bool:
    if normalized.is_timeout:
        return True
    name = _exc_type_name(exc)
    if "timeout" in name:
        return True
    return _status_in(normalized, (408,))


def _rule_transient_network(exc, normalized) -> bool:
    if normalized.is_network_error:
        return True
    name = _exc_type_name(exc)
    return any(
        sig in name
        for sig in (
            "connection",
            "connectionerror",
            "remotedisconnected",
            "incompleteread",
            "connectionreset",
            "networkerror",
            "sslerror",
        )
    )


def _rule_server_5xx(exc, normalized) -> bool:
    code = normalized.status_code
    return code is not None and 500 <= code < 600


def _rule_validation(exc, normalized) -> bool:
    if _status_in(normalized, (400, 422)):
        return True
    name = _exc_type_name(exc)
    if "validation" in name or "valueerror" in name or "schema" in name:
        return True
    msg = _exc_message(exc, normalized)
    return any(
        signal in msg
        for signal in (
            "invalid request",
            "schema validation",
            "json schema",
            "field required",
            "missing required",
        )
    )


def _rule_content_filter(exc, normalized) -> bool:
    msg = _exc_message(exc, normalized)
    if not msg:
        return False
    return any(
        signal in msg
        for signal in (
            "content filter",
            "content_policy",
            "safety filter",
            "harm category",
            "violates",
            "blocked by",
        )
    )


def _rule_idempotency_conflict(exc, normalized) -> bool:
    # A duplicate the upstream already processed. Retrying it is the same as
    # retrying a 200 OK that already drained the wallet — so this must be
    # caught *before* the generic conflict/5xx rules.
    if _status_in(normalized, (409,)):
        return True
    msg = _exc_message(exc, normalized)
    return any(
        signal in msg
        for signal in (
            "idempotenc",
            "duplicate request",
            "already processed",
            "already exists",
            "duplicate transaction",
        )
    )


def _rule_evidence_stale(exc, normalized) -> bool:
    # The context snapshot that justified the call no longer matches reality.
    # Retrying with the same args guarantees another failure — the fix is to
    # refresh evidence first, which only the dispatcher can do.
    if _status_in(normalized, (412, 428)):  # precondition failed / required
        return True
    msg = _exc_message(exc, normalized)
    return any(
        signal in msg
        for signal in (
            "precondition failed",
            "version mismatch",
            "etag",
            "stale",
            "out of date",
            "modified since",
        )
    )


def _rule_policy_denied(exc, normalized) -> bool:
    # A policy/gateway refusal — distinct from auth (401/403). The model can't
    # work around a policy decision; it must escalate to a human.
    msg = _exc_message(exc, normalized)
    if not msg:
        return False
    return any(
        signal in msg
        for signal in (
            "denied by policy",
            "policy denied",
            "not permitted by policy",
            "gateway denied",
            "blocked by policy",
        )
    )


def _rule_refusal(exc, normalized) -> bool:
    code = (normalized.error_code or "").lower()
    if code in {"refusal", "model_refusal"}:
        return True
    msg = _exc_message(exc, normalized)
    return any(
        signal in msg
        for signal in (
            "i cannot help with that",
            "i can't help with that",
            "i won't",
            "model refused",
            "refused to comply",
        )
    )


# Order matters — the first matching rule wins. We put high-signal
# specific kinds (budget, refusal, content filter) ahead of broader
# HTTP-status-based rules so the classifier surfaces the most useful
# label when several would fire.
_DEFAULT_RULES: tuple[ClassificationRule, ...] = (
    # Tool-result kinds first — high-signal and must beat the broad HTTP rules
    # (409 idempotency before generic 5xx; 412 stale before generic 4xx). The
    # legacy ``action`` here is conservative (never blind-retry); the real
    # routing lives in compensation.PLAYBOOK keyed on ``kind``.
    ClassificationRule(
        "idempotency_conflict",
        ErrorKind.IDEMPOTENCY_CONFLICT,
        ErrorAction.FAIL_FAST,
        _rule_idempotency_conflict,
    ),
    ClassificationRule(
        "evidence_stale",
        ErrorKind.EVIDENCE_STALE,
        ErrorAction.FAIL_FAST,
        _rule_evidence_stale,
    ),
    ClassificationRule(
        "policy_denied",
        ErrorKind.POLICY_DENIED,
        ErrorAction.REQUIRE_APPROVAL,
        _rule_policy_denied,
    ),
    ClassificationRule(
        "budget_exhausted",
        ErrorKind.BUDGET_EXHAUSTED,
        ErrorAction.FALLBACK_PROVIDER,
        _rule_budget_exhausted,
    ),
    ClassificationRule(
        "content_filter",
        ErrorKind.CONTENT_FILTER,
        ErrorAction.REQUIRE_APPROVAL,
        _rule_content_filter,
    ),
    ClassificationRule(
        "refusal",
        ErrorKind.REFUSAL,
        ErrorAction.REQUIRE_APPROVAL,
        _rule_refusal,
    ),
    ClassificationRule(
        "auth",
        ErrorKind.AUTH,
        ErrorAction.FAIL_FAST,
        _rule_auth,
    ),
    ClassificationRule(
        "rate_limited",
        ErrorKind.RATE_LIMITED,
        ErrorAction.RETRY_WITH_BACKOFF,
        _rule_rate_limited,
    ),
    ClassificationRule(
        "timeout",
        ErrorKind.TIMEOUT,
        ErrorAction.RETRY_WITH_BACKOFF,
        _rule_timeout,
    ),
    ClassificationRule(
        "transient_network",
        ErrorKind.TRANSIENT_NETWORK,
        ErrorAction.RETRY_WITH_BACKOFF,
        _rule_transient_network,
    ),
    ClassificationRule(
        "server_5xx",
        ErrorKind.SERVER,
        ErrorAction.RETRY_WITH_BACKOFF,
        _rule_server_5xx,
    ),
    ClassificationRule(
        "validation",
        ErrorKind.VALIDATION,
        ErrorAction.FAIL_FAST,
        _rule_validation,
    ),
)


# ---------------------------------------------------------------------------
# Classifier
# ---------------------------------------------------------------------------


@dataclass
class ErrorClassifier:
    """Apply ordered rules and return a :class:`ClassifiedError`.

    Construct with the default rule set (most callers want this) or
    supply your own. Custom adapter rules can be prepended via
    :meth:`register` so they take priority over the built-ins.
    """

    rules: list[ClassificationRule] = field(default_factory=lambda: list(_DEFAULT_RULES))

    def register(self, rule: ClassificationRule, *, prepend: bool = True) -> None:
        """Register an additional rule.

        Default is to *prepend* so adapter-specific rules win over the
        broad built-ins. Pass ``prepend=False`` to append.
        """

        if prepend:
            self.rules.insert(0, rule)
        else:
            self.rules.append(rule)

    def classify(
        self,
        exc: BaseException | None = None,
        *,
        normalized: NormalizedModelError | None = None,
    ) -> ClassifiedError:
        """Classify *exc* / *normalized*.

        At least one of ``exc`` or ``normalized`` must be provided; if
        only ``exc`` is given an empty :class:`NormalizedModelError`
        with the message filled in is used. The first matching rule
        wins; if nothing matches, returns ``ErrorKind.UNKNOWN`` with
        ``ErrorAction.FAIL_FAST``.
        """

        if exc is None and normalized is None:
            raise ValueError("classify() requires exc or normalized")
        if normalized is None:
            normalized = NormalizedModelError(
                message=str(exc) if exc is not None else None,
            )

        for rule in self.rules:
            try:
                if rule.match(exc, normalized):
                    return ClassifiedError(
                        kind=rule.kind,
                        action=rule.action,
                        normalized=normalized,
                        rule_name=rule.name,
                        message=normalized.message or (str(exc) if exc else ""),
                    )
            except Exception:  # noqa: BLE001  # silent-ok: bad rule shouldn't kill classify
                continue

        return ClassifiedError(
            kind=ErrorKind.UNKNOWN,
            action=ErrorAction.FAIL_FAST,
            normalized=normalized,
            rule_name="",
            message=normalized.message or (str(exc) if exc else ""),
        )


# Module-level singleton for callers that don't need a custom rule set.
_DEFAULT_CLASSIFIER = ErrorClassifier()


def default_classifier() -> ErrorClassifier:
    """Return the shared default :class:`ErrorClassifier` instance."""

    return _DEFAULT_CLASSIFIER
