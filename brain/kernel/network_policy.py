"""Outbound network governance for tool HTTP calls.

Tools that call ``httpx`` (or ``requests``) currently reach any host
the network can route to. For SOC2-grade observability we need two
things on every outbound call:

1. A **policy check** — does the active :class:`ExecPolicy` (Wave 4A)
   allow this host? If not, the call must fail with a deterministic
   :class:`NetworkPolicyError` so the calling tool sees a real
   exception rather than a hung socket.
2. A **structured audit record** — every check (allowed *or*
   forbidden) lands in a daily-rolling JSONL log so reviewers can
   reconstruct exactly which hosts were contacted, by which agent,
   under which run.

This module is **observation-first**. The default decision when no
rule matches is to *allow* (with a WARNING) — Wave 4C's sandbox is
the harder enforcement layer; this filter exists to make every
outbound call visible and to forbid the hosts that policy explicitly
denies.

Active tool correlation: the runner / agent code sets a
:class:`contextvars.ContextVar` (:func:`set_active_tool`) before
making an outbound call so the network audit row knows which tool
triggered it. The contextvar is best-effort — when unset, the audit
row's ``tool_name`` is ``None``.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from contextvars import ContextVar, Token
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

from brain.kernel.audit import AuditLogWriter

__all__ = [
    "NetworkAuditRecord",
    "NetworkPolicyError",
    "NetworkPolicyFilter",
    "active_tool",
    "get_default_network_policy_filter",
    "reset_active_tool",
    "reset_default_network_policy_filter",
    "set_active_tool",
    "set_egress_allowlist",
    "egress_allowlist",
    "assert_url_allowed",
    "guarded_urlopen",
    "install_httpx_egress_guard",
]

_LOG = logging.getLogger("brain.kernel.network_policy")

# Process-global egress allowlist (set by the governance gate from settings).
# Consulted by _fallback_check_network so the process-wide NetworkPolicyFilter
# enforces deny-by-default egress at the HTTP-client layer (harness-audit #20).
_EGRESS_ALLOWLIST: frozenset[str] = frozenset()
_EGRESS_DEFAULT_DENY: bool = False


def set_egress_allowlist(hosts: object, *, default_deny: bool = False) -> None:
    """Set the process egress allowlist + deny-by-default flag, then reset the
    default filter so the new policy takes effect immediately."""
    global _EGRESS_ALLOWLIST, _EGRESS_DEFAULT_DENY
    try:
        _EGRESS_ALLOWLIST = frozenset(str(h).lower() for h in (hosts or []) if str(h).strip())
    except TypeError:
        _EGRESS_ALLOWLIST = frozenset()
    _EGRESS_DEFAULT_DENY = bool(default_deny)
    reset_default_network_policy_filter()


def egress_allowlist() -> tuple[str, ...]:
    return tuple(sorted(_EGRESS_ALLOWLIST))


def _egress_host_allowed(host: str) -> bool:
    h = (host or "").strip().lower().split(":")[0]
    if not h:
        return True
    return any(h == a or h.endswith("." + a) for a in _EGRESS_ALLOWLIST)


# ---------------------------------------------------------------------------
# Active-tool ContextVar
# ---------------------------------------------------------------------------


_active_tool_var: ContextVar[str | None] = ContextVar("kernel_active_tool", default=None)


def set_active_tool(name: str | None) -> Token[str | None]:
    """Stamp *name* as the active tool for the current async/thread context.

    Returns the :class:`Token` so callers can pair with
    :func:`reset_active_tool` for clean teardown.
    """

    return _active_tool_var.set(name)


def active_tool() -> str | None:
    """Return the active tool name set on the current context (or ``None``)."""

    return _active_tool_var.get()


def reset_active_tool(token: Token[str | None]) -> None:
    """Restore the previous active-tool value via *token*."""

    _active_tool_var.reset(token)


# ---------------------------------------------------------------------------
# Errors + records
# ---------------------------------------------------------------------------


class NetworkPolicyError(Exception):
    """Raised when an outbound network call is forbidden by policy."""


@dataclass(frozen=True, slots=True)
class NetworkAuditRecord:
    """One row in the network-decision audit log.

    Mirrors :class:`brain.kernel.audit.ToolDecisionAudit` semantics but
    is scoped to a single outbound HTTP request rather than a tool
    call. ``blocked`` is a derived flag the writer uses to filter for
    forbidden traffic at a glance.
    """

    ts: str
    run_id: str | None
    trace_id: str | None
    tool_name: str | None
    host: str
    protocol: str
    method: str
    decision: str  # "allow" | "forbidden" | "prompt"
    matched_rules: tuple[str, ...]
    justification: str | None
    blocked: bool

    def to_jsonl(self) -> str:
        import json

        payload = asdict(self)
        payload["matched_rules"] = list(self.matched_rules)
        return json.dumps(payload, separators=(",", ":"), sort_keys=True, ensure_ascii=False)


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Fallback deny list (used when ExecPolicy is not yet importable)
# ---------------------------------------------------------------------------


# Minimal in-module fallback: RFC 1918 private space (commonly
# guarded against SSRF in cloud-hosted agents), localhost, and
# the ``*.internal`` suffix some corporate DNS schemes use for
# internal services. The fallback returns ``"allow"`` for
# everything else — this is observation-first; the real deny logic
# is Wave 4A's :class:`ExecPolicy`.
_FALLBACK_DENY_HOSTS = (
    "localhost",
    "127.0.0.1",
    "0.0.0.0",
    "::1",
)
_FALLBACK_DENY_SUFFIXES = (
    ".internal",
    ".local",
)
_FALLBACK_DENY_PREFIXES = (
    "10.",
    "192.168.",
    "169.254.",  # link-local / IMDS
)
_FALLBACK_DENY_RANGES_172 = tuple(f"172.{i}." for i in range(16, 32))


def _fallback_check_network(host: str, protocol: str) -> dict[str, Any]:
    """Default-allow checker used when :mod:`brain.kernel.execpolicy` is absent.

    Returns the same shape :class:`ExecPolicy.check_network` is
    expected to return (we duck-type — see :class:`NetworkPolicyFilter`
    for the consumer side).
    """

    h = (host or "").strip().lower()
    if h in _FALLBACK_DENY_HOSTS:
        return {
            "decision": "forbidden",
            "matched_rules": ("fallback:loopback",),
            "justification": f"loopback host {h!r} blocked by built-in fallback rules",
            "heuristic_applied": True,
        }
    if any(h.endswith(suffix) for suffix in _FALLBACK_DENY_SUFFIXES):
        return {
            "decision": "forbidden",
            "matched_rules": ("fallback:internal_suffix",),
            "justification": f"host {h!r} matches an internal-network suffix",
            "heuristic_applied": True,
        }
    if any(h.startswith(prefix) for prefix in _FALLBACK_DENY_PREFIXES):
        return {
            "decision": "forbidden",
            "matched_rules": ("fallback:rfc1918",),
            "justification": f"host {h!r} sits in RFC 1918 private space",
            "heuristic_applied": True,
        }
    if any(h.startswith(prefix) for prefix in _FALLBACK_DENY_RANGES_172):
        return {
            "decision": "forbidden",
            "matched_rules": ("fallback:rfc1918",),
            "justification": f"host {h!r} sits in RFC 1918 private space",
            "heuristic_applied": True,
        }
    # Egress allowlist (deny-by-default) — harness-audit #20. Active when an
    # allowlist is set or deny-by-default is on; an unlisted host is forbidden.
    if (_EGRESS_DEFAULT_DENY or _EGRESS_ALLOWLIST) and not _egress_host_allowed(h):
        return {
            "decision": "forbidden",
            "matched_rules": ("egress:not_allowlisted",),
            "justification": f"host {h!r} is not on the egress allowlist",
            "heuristic_applied": True,
        }
    return {
        "decision": "allow",
        "matched_rules": (),
        "justification": None,
        "heuristic_applied": True,
    }


def _resolve_policy_check_fn() -> Callable[[str, str], Any]:
    """Lazy-import :class:`ExecPolicy` from Wave 4A; fall back if absent.

    Wave 4A is in flight; this slice must not hard-import its module.
    We try once at filter-construction time, but the import is
    rewindable: tests can monkey-patch ``brain.kernel.execpolicy`` and
    construct a fresh filter to pick up the change.
    """

    try:
        from brain.kernel import execpolicy  # type: ignore[attr-defined]
    except ImportError:
        return _fallback_check_network

    get_default = getattr(execpolicy, "get_default_policy", None)
    if get_default is None:
        return _fallback_check_network

    try:
        policy = get_default()
    except Exception as exc:  # noqa: BLE001 — fail-soft to fallback
        _LOG.warning("execpolicy default unavailable, using fallback: %s", exc)
        return _fallback_check_network

    check_network = getattr(policy, "check_network", None)
    if check_network is None or not callable(check_network):
        return _fallback_check_network

    # ExecPolicy.check_network is keyword-only (*, host, protocol).
    # Wrap it so this module can call _policy_check_fn(host, protocol)
    # positionally — keeps the duck-typed Callable[[str, str], Any] shape
    # contract stable on both sides.
    def _adapter(host: str, protocol: str) -> Any:
        return check_network(host=host, protocol=protocol)

    return _adapter


# ---------------------------------------------------------------------------
# Filter
# ---------------------------------------------------------------------------


class NetworkPolicyFilter:
    """Apply :class:`ExecPolicy` to every outbound request and audit it.

    Two integration surfaces:

    * :meth:`check` — explicit synchronous call. Tools that don't go
      through httpx (e.g. raw sockets) can still get the audit row by
      invoking this directly before opening the connection.
    * :meth:`httpx_request_hook` — returns a callable suitable for
      registration as an ``httpx`` ``event_hook[\"request\"]`` entry.
      The hook calls :meth:`check`; on a forbidden decision it raises
      :class:`NetworkPolicyError` so the request is never sent.

    Auditing happens on **every** check, blocked or not. Forbidden
    rows carry ``blocked=True``; allow/prompt rows carry
    ``blocked=False``.
    """

    def __init__(
        self,
        *,
        policy_check_fn: Callable[[str, str], Any] | None = None,
        audit_writer: AuditLogWriter | None = None,
        default_decision: str = "prompt",
    ) -> None:
        self._policy_check_fn = policy_check_fn or _resolve_policy_check_fn()
        self._writer = audit_writer or AuditLogWriter(filename_prefix="network")
        if default_decision not in {"allow", "prompt", "forbidden"}:
            raise ValueError(
                f"default_decision must be allow|prompt|forbidden, got {default_decision!r}"
            )
        self._default_decision = default_decision

    # ------------------------------------------------------------------
    # Core decision
    # ------------------------------------------------------------------

    def check(
        self,
        *,
        host: str,
        protocol: str = "https",
        method: str = "GET",
        run_id: str | None = None,
        trace_id: str | None = None,
    ) -> NetworkAuditRecord:
        """Decide + audit one outbound request. Always returns a record."""

        decision = "allow"
        matched_rules: tuple[str, ...] = ()
        justification: str | None = None

        try:
            raw = self._policy_check_fn(host, protocol)
        except Exception as exc:  # noqa: BLE001 — never crash the call site
            _LOG.warning("network_policy: check_network raised for host=%s: %s", host, exc)
            raw = {
                "decision": self._default_decision,
                "matched_rules": (f"error:{type(exc).__name__}",),
                "justification": f"policy check raised: {exc}",
            }

        decision, matched_rules, justification = _normalise_policy_result(
            raw, default=self._default_decision
        )

        if decision == "prompt":
            # Network filter is observation-first. Prompt → allow with a
            # WARNING so the run can keep moving; Wave 4C's sandbox is
            # where prompt-style enforcement lives.
            _LOG.warning(
                "network_policy: prompt decision for host=%s, allowing (observe-only)",
                host,
            )

        blocked = decision == "forbidden"
        record = NetworkAuditRecord(
            ts=_iso_now(),
            run_id=run_id,
            trace_id=trace_id,
            tool_name=active_tool(),
            host=host,
            protocol=protocol,
            method=method.upper(),
            decision=decision,
            matched_rules=matched_rules,
            justification=justification,
            blocked=blocked,
        )
        # Pipe the JSONL line through the audit writer infrastructure.
        # We don't reuse ToolDecisionAudit because its schema is tied
        # to tool calls; a network row is its own first-class artifact.
        self._write_record(record)
        return record

    # ------------------------------------------------------------------
    # httpx hook
    # ------------------------------------------------------------------

    def httpx_request_hook(self) -> Callable[[Any], None]:
        """Return a function suitable for ``httpx`` ``event_hooks['request']``.

        The hook extracts ``host``, ``scheme``, and ``method`` from the
        ``httpx.Request`` (duck-typed — we only touch ``.url.host``,
        ``.url.scheme``, ``.method``) and forwards to :meth:`check`.
        On a forbidden decision it raises :class:`NetworkPolicyError`,
        which ``httpx`` surfaces as a request failure to the caller.
        """

        filter_self = self

        def _hook(request: Any) -> None:
            url = getattr(request, "url", None)
            host = getattr(url, "host", "") or ""
            protocol = getattr(url, "scheme", "https") or "https"
            method = getattr(request, "method", "GET") or "GET"
            record = filter_self.check(host=host, protocol=protocol, method=method)
            if record.blocked:
                raise NetworkPolicyError(
                    f"network policy forbids {protocol}://{host} "
                    f"(matched: {', '.join(record.matched_rules) or 'no-rule'})"
                )

        return _hook

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _write_record(self, record: NetworkAuditRecord) -> None:
        try:
            line = record.to_jsonl() + "\n"
        except (TypeError, ValueError) as exc:
            _LOG.warning("network_policy: serialise failed (%s): %s", record.host, exc)
            return

        # Reuse AuditLogWriter's append-safe path infrastructure via a
        # small direct write — the writer's public ``write`` takes a
        # ToolDecisionAudit, so we re-implement the append using the
        # same primitives. Keeping this close to AuditLogWriter so any
        # future hardening (e.g. compression, sync-to-disk) flows
        # through one place.
        import os

        from brain.kernel.audit import _PosixFlock  # private but co-owned

        try:
            with self._writer._lock:  # noqa: SLF001 — co-owned by audit module
                self._writer._dir.mkdir(parents=True, exist_ok=True)  # noqa: SLF001
                path = self._writer.path_for()
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                try:
                    with _PosixFlock(fd):
                        os.write(fd, line.encode("utf-8"))
                finally:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
        except OSError as exc:
            _LOG.warning("network_policy: append failed for host=%s: %s", record.host, exc)


def _normalise_policy_result(raw: Any, *, default: str) -> tuple[str, tuple[str, ...], str | None]:
    """Coerce an ExecPolicy.check_network result into the audit shape.

    The Wave 4A interface returns either a dict
    (``{"decision": …, "matched_rules": …, "justification": …}``) or
    an enum-bearing object (``.decision``, ``.matched_rules``,
    ``.justification``). We duck-type both to keep the contract loose
    — Wave 4A hasn't pinned its exact shape yet.
    """

    if raw is None:
        return default, (), None

    if isinstance(raw, dict):
        decision = str(raw.get("decision") or default).lower()
        rules = raw.get("matched_rules") or ()
        justification = raw.get("justification")
    else:
        decision_attr = getattr(raw, "decision", default)
        decision = str(getattr(decision_attr, "value", decision_attr)).lower()
        rules = getattr(raw, "matched_rules", ()) or ()
        justification = getattr(raw, "justification", None)

    if decision not in {"allow", "forbidden", "prompt"}:
        decision = default
    return decision, tuple(rules), justification


# ---------------------------------------------------------------------------
# Process singleton
# ---------------------------------------------------------------------------


_DEFAULT_FILTER: NetworkPolicyFilter | None = None
_DEFAULT_FILTER_LOCK = threading.Lock()


# Cloud-metadata / IMDS endpoints — pure SSRF targets with no legitimate agent
# use. Blocked ALWAYS, regardless of ExecPolicy or allowlist config, because a
# prompt-injected fetch of these is the classic credential-theft vector.
_IMDS_HOSTS: frozenset[str] = frozenset(
    {
        "169.254.169.254",  # AWS / Azure / GCP IMDS
        "metadata.google.internal",
        "metadata.goog",
        "100.100.100.200",  # Alibaba Cloud
        "fd00:ec2::254",  # AWS IMDSv2 IPv6
    }
)


def _egress_aware_check(host: str, protocol: str) -> dict[str, Any]:
    """The universal egress decision (harness-audit #20). Order matters:

    1. IMDS / cloud-metadata hosts are forbidden ALWAYS (SSRF hard stop).
    2. When an allowlist / deny-by-default is configured, an unlisted host is
       forbidden (covers localhost / RFC-1918 / arbitrary exfil in locked-down
       mode) — this wins over ExecPolicy's default-allow.
    3. Otherwise fall through to ExecPolicy / the built-in loopback fallback.

    Installed as the default filter's check fn unconditionally so IMDS protection
    and the audit trail apply to every outbound call, not only when an allowlist
    is set."""
    h = (host or "").strip().lower().split(":")[0]
    if h in _IMDS_HOSTS:
        return {
            "decision": "forbidden",
            "matched_rules": ("ssrf:cloud_metadata",),
            "justification": f"cloud-metadata host {h!r} blocked (SSRF hard stop)",
            "heuristic_applied": True,
        }
    if (_EGRESS_DEFAULT_DENY or _EGRESS_ALLOWLIST) and not _egress_host_allowed(h):
        return {
            "decision": "forbidden",
            "matched_rules": ("egress:not_allowlisted",),
            "justification": f"host {h!r} is not on the egress allowlist",
            "heuristic_applied": True,
        }
    return _resolve_policy_check_fn()(host, protocol)


def get_default_network_policy_filter() -> NetworkPolicyFilter:
    """Return the process-wide default filter (created on first call).

    Always uses :func:`_egress_aware_check` so IMDS/SSRF protection and the audit
    trail apply universally; the allowlist / deny-by-default add the locked-down
    enforcement on top (harness-audit #20)."""

    global _DEFAULT_FILTER
    if _DEFAULT_FILTER is None:
        with _DEFAULT_FILTER_LOCK:
            if _DEFAULT_FILTER is None:
                _DEFAULT_FILTER = NetworkPolicyFilter(policy_check_fn=_egress_aware_check)
    return _DEFAULT_FILTER


def reset_default_network_policy_filter() -> None:
    """Clear the process-wide filter (re-resolved on next get). For tests."""

    global _DEFAULT_FILTER
    with _DEFAULT_FILTER_LOCK:
        _DEFAULT_FILTER = None


# ---------------------------------------------------------------------------
# Egress chokepoint — every outbound HTTP call in the agent routes through here
# ---------------------------------------------------------------------------


def assert_url_allowed(url: str, *, method: str = "GET") -> None:
    """Check *url* against the process egress policy; raise if forbidden.

    The single chokepoint for outbound HTTP (harness-audit #20). Blocks
    loopback / RFC-1918 / cloud-metadata (SSRF) hosts always, the egress
    allowlist when configured, and audits every call — regardless of which
    HTTP client the tool uses. Tools that go through ``httpx`` use the request
    hook instead; raw ``urllib`` / SDK callers call this first."""
    from urllib.parse import urlparse

    parsed = urlparse(url if "://" in str(url) else f"//{url}", scheme="https")
    host = parsed.hostname or ""
    protocol = parsed.scheme or "https"
    record = get_default_network_policy_filter().check(host=host, protocol=protocol, method=method)
    if record.blocked:
        raise NetworkPolicyError(
            f"network policy forbids {protocol}://{host} "
            f"(matched: {', '.join(record.matched_rules) or 'no-rule'})"
        )


def guarded_urlopen(req: Any, *, timeout: float = 30.0, opener: Any | None = None) -> Any:
    """``urllib.request.urlopen`` wrapper that enforces the egress policy first.

    Drop-in for ``urlrequest.urlopen(req, timeout=...)`` at every raw-urllib egress
    site, so those paths get the same SSRF/allowlist/audit guarantees as httpx."""
    import urllib.request as _u

    url = getattr(req, "full_url", None) or (req if isinstance(req, str) else str(req))
    method = req.get_method() if hasattr(req, "get_method") else "GET"
    assert_url_allowed(url, method=method)
    return (opener or _u).urlopen(req, timeout=timeout)


# ---------------------------------------------------------------------------
# Transport-universal httpx guard
# ---------------------------------------------------------------------------

_HTTPX_GUARD_INSTALLED = False


def install_httpx_egress_guard() -> bool:
    """Make egress enforcement transport-universal for **every** httpx client.

    Patches ``httpx.HTTPTransport.handle_request`` and
    ``httpx.AsyncHTTPTransport.handle_async_request`` so any httpx client — MCP,
    connectors (asana/notion/github/…), or a future tool's own ``httpx.Client`` —
    is checked, with no per-client opt-in (harness-audit #20).

    Enforcement is **scoped to an active tool context** (:func:`active_tool`): a
    tool's outbound call is gated, but the harness's own LLM-provider / telemetry
    httpx calls (made outside any tool) are not — so deny-by-default never breaks
    the agent's own model traffic. Idempotent; returns True if installed/active."""
    global _HTTPX_GUARD_INSTALLED
    if _HTTPX_GUARD_INSTALLED:
        return True
    try:
        import httpx
    except Exception:
        return False

    def _enforce(request: Any) -> None:
        # Only gate egress that a tool initiated; leave provider/telemetry traffic.
        if active_tool() is None:
            return
        try:
            url = str(getattr(request, "url", ""))
            method = getattr(request, "method", "GET") or "GET"
        except Exception:
            return
        assert_url_allowed(url, method=method)

    _sync_orig = httpx.HTTPTransport.handle_request

    def _sync_guarded(self: Any, request: Any) -> Any:
        _enforce(request)
        return _sync_orig(self, request)

    httpx.HTTPTransport.handle_request = _sync_guarded  # type: ignore[method-assign]

    try:
        _async_orig = httpx.AsyncHTTPTransport.handle_async_request

        async def _async_guarded(self: Any, request: Any) -> Any:
            _enforce(request)
            return await _async_orig(self, request)

        httpx.AsyncHTTPTransport.handle_async_request = _async_guarded  # type: ignore[method-assign]
    except Exception:
        pass

    _HTTPX_GUARD_INSTALLED = True
    return True
