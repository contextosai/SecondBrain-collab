"""Tests for :mod:`brain.kernel.network_policy` — host policy + audit.

Covers:
  * ``NetworkPolicyFilter.check`` decision normalisation (ExecPolicy dict
    or duck-typed object, fallback when execpolicy is unavailable).
  * httpx event hook raising :class:`NetworkPolicyError` on forbidden
    hosts (mocked httpx.Request — no real network calls).
  * ``active_tool`` ContextVar threads into ``NetworkAuditRecord``.
  * Fallback deny list catches RFC 1918, loopback, ``*.internal``.
  * Daily-rolling JSONL append for every check, blocked or not.
  * Singleton plumbing + reset for tests.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from brain.kernel.audit import AuditLogWriter, reset_default_audit_writer
from brain.kernel.network_policy import (
    NetworkAuditRecord,
    NetworkPolicyError,
    NetworkPolicyFilter,
    _fallback_check_network,
    active_tool,
    get_default_network_policy_filter,
    reset_active_tool,
    reset_default_network_policy_filter,
    set_active_tool,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset_singletons():
    reset_default_audit_writer()
    reset_default_network_policy_filter()
    yield
    reset_default_audit_writer()
    reset_default_network_policy_filter()


@pytest.fixture
def writer(tmp_path: Path) -> AuditLogWriter:
    return AuditLogWriter(audit_dir=tmp_path / "audit", filename_prefix="network")


def _lines(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


# ---------------------------------------------------------------------------
# active_tool ContextVar
# ---------------------------------------------------------------------------


def test_active_tool_defaults_to_none():
    assert active_tool() is None


def test_set_and_reset_active_tool_roundtrip():
    token = set_active_tool("vault.search")
    try:
        assert active_tool() == "vault.search"
    finally:
        reset_active_tool(token)
    assert active_tool() is None


# ---------------------------------------------------------------------------
# Decision normalisation
# ---------------------------------------------------------------------------


def test_check_with_dict_policy_allow(writer):
    def fake_check(host: str, protocol: str):
        return {
            "decision": "allow",
            "matched_rules": ("rule:test_allow",),
            "justification": "trusted upstream",
        }

    f = NetworkPolicyFilter(policy_check_fn=fake_check, audit_writer=writer)
    rec = f.check(host="api.anthropic.com", protocol="https", method="GET")
    assert rec.decision == "allow"
    assert rec.matched_rules == ("rule:test_allow",)
    assert rec.justification == "trusted upstream"
    assert rec.blocked is False
    assert rec.host == "api.anthropic.com"
    assert rec.protocol == "https"
    assert rec.method == "GET"


def test_check_with_dict_policy_forbidden(writer):
    def fake_check(host: str, protocol: str):
        return {
            "decision": "forbidden",
            "matched_rules": ("rule:internal",),
            "justification": "internal network",
        }

    f = NetworkPolicyFilter(policy_check_fn=fake_check, audit_writer=writer)
    rec = f.check(host="db.internal", protocol="https")
    assert rec.decision == "forbidden"
    assert rec.blocked is True


def test_check_with_object_policy(writer):
    class FakeDecision:
        decision = "allow"
        matched_rules = ("via:object",)
        justification = "object-shaped result"

    def fake_check(host: str, protocol: str):
        return FakeDecision()

    f = NetworkPolicyFilter(policy_check_fn=fake_check, audit_writer=writer)
    rec = f.check(host="github.com")
    assert rec.decision == "allow"
    assert rec.matched_rules == ("via:object",)


def test_check_with_enum_decision_attr(writer):
    """Object whose .decision is an enum should still normalise."""

    from enum import StrEnum

    class D(StrEnum):
        ALLOW = "allow"

    class FakeDecision:
        decision = D.ALLOW
        matched_rules: tuple = ()
        justification = None

    def fake_check(host: str, protocol: str):
        return FakeDecision()

    f = NetworkPolicyFilter(policy_check_fn=fake_check, audit_writer=writer)
    rec = f.check(host="api.openai.com")
    assert rec.decision == "allow"


def test_check_unknown_decision_falls_back_to_default(writer):
    def fake_check(host: str, protocol: str):
        return {"decision": "nonsense", "matched_rules": (), "justification": None}

    f = NetworkPolicyFilter(
        policy_check_fn=fake_check, audit_writer=writer, default_decision="forbidden"
    )
    rec = f.check(host="weird.example")
    assert rec.decision == "forbidden"


def test_check_policy_exception_falls_back(writer):
    def fake_check(host: str, protocol: str):
        raise RuntimeError("policy backend down")

    f = NetworkPolicyFilter(
        policy_check_fn=fake_check, audit_writer=writer, default_decision="prompt"
    )
    rec = f.check(host="api.example.com")
    assert rec.decision == "prompt"
    assert rec.matched_rules == ("error:RuntimeError",)
    assert "policy check raised" in (rec.justification or "")


def test_invalid_default_decision_raises():
    with pytest.raises(ValueError, match="default_decision must be"):
        NetworkPolicyFilter(default_decision="maybe")


# ---------------------------------------------------------------------------
# Fallback deny list (used when execpolicy is unimportable)
# ---------------------------------------------------------------------------


def test_fallback_blocks_loopback(writer):
    # Use the fallback checker explicitly — exercises the deny semantics
    # independent of whether ExecPolicy happens to be importable.
    f = NetworkPolicyFilter(policy_check_fn=_fallback_check_network, audit_writer=writer)
    rec = f.check(host="127.0.0.1")
    assert rec.decision == "forbidden"
    assert "loopback" in (rec.justification or "")


def test_fallback_blocks_rfc1918(writer):
    f = NetworkPolicyFilter(policy_check_fn=_fallback_check_network, audit_writer=writer)
    rec = f.check(host="10.0.0.5")
    assert rec.decision == "forbidden"
    assert "RFC 1918" in (rec.justification or "") or "rfc1918" in (
        " ".join(rec.matched_rules)
    )


def test_fallback_blocks_172_16_through_31(writer):
    f = NetworkPolicyFilter(policy_check_fn=_fallback_check_network, audit_writer=writer)
    rec = f.check(host="172.20.1.1")
    assert rec.decision == "forbidden"


def test_fallback_blocks_internal_suffix(writer):
    f = NetworkPolicyFilter(policy_check_fn=_fallback_check_network, audit_writer=writer)
    rec = f.check(host="api.corp.internal")
    assert rec.decision == "forbidden"


def test_fallback_allows_public_host(writer):
    f = NetworkPolicyFilter(policy_check_fn=_fallback_check_network, audit_writer=writer)
    rec = f.check(host="api.anthropic.com")
    assert rec.decision == "allow"


# ---------------------------------------------------------------------------
# httpx event hook
# ---------------------------------------------------------------------------


def test_httpx_hook_allows_safe_host(writer):
    def fake_check(host: str, protocol: str):
        return {"decision": "allow", "matched_rules": (), "justification": None}

    f = NetworkPolicyFilter(policy_check_fn=fake_check, audit_writer=writer)
    hook = f.httpx_request_hook()
    fake_req = SimpleNamespace(
        url=SimpleNamespace(host="api.anthropic.com", scheme="https"),
        method="POST",
    )
    # Must NOT raise.
    hook(fake_req)


def test_httpx_hook_raises_on_forbidden_host(writer):
    def fake_check(host: str, protocol: str):
        return {
            "decision": "forbidden",
            "matched_rules": ("rule:blocked",),
            "justification": "explicit deny",
        }

    f = NetworkPolicyFilter(policy_check_fn=fake_check, audit_writer=writer)
    hook = f.httpx_request_hook()
    fake_req = SimpleNamespace(
        url=SimpleNamespace(host="evil.example.com", scheme="https"),
        method="GET",
    )
    with pytest.raises(NetworkPolicyError, match="forbids"):
        hook(fake_req)


# ---------------------------------------------------------------------------
# Audit row correlation + persistence
# ---------------------------------------------------------------------------


def test_audit_row_carries_active_tool(writer):
    def fake_check(host: str, protocol: str):
        return {"decision": "allow", "matched_rules": (), "justification": None}

    f = NetworkPolicyFilter(policy_check_fn=fake_check, audit_writer=writer)
    token = set_active_tool("vault.search")
    try:
        rec = f.check(host="api.example.com")
    finally:
        reset_active_tool(token)
    assert rec.tool_name == "vault.search"


def test_check_writes_jsonl_for_every_call(writer, tmp_path):
    def fake_check(host: str, protocol: str):
        return {"decision": "allow", "matched_rules": (), "justification": None}

    f = NetworkPolicyFilter(policy_check_fn=fake_check, audit_writer=writer)
    f.check(host="a.example.com")
    f.check(host="b.example.com")
    f.check(host="c.example.com")

    rows = _lines(writer.path_for())
    assert len(rows) == 3
    hosts = {r["host"] for r in rows}
    assert hosts == {"a.example.com", "b.example.com", "c.example.com"}


def test_forbidden_check_persists_blocked_flag(writer):
    def fake_check(host: str, protocol: str):
        return {
            "decision": "forbidden",
            "matched_rules": ("rule:deny",),
            "justification": "no",
        }

    f = NetworkPolicyFilter(policy_check_fn=fake_check, audit_writer=writer)
    f.check(host="forbidden.example.com")
    rows = _lines(writer.path_for())
    assert len(rows) == 1
    assert rows[0]["blocked"] is True
    assert rows[0]["decision"] == "forbidden"


def test_run_and_trace_id_propagate_into_record(writer):
    def fake_check(host: str, protocol: str):
        return {"decision": "allow", "matched_rules": (), "justification": None}

    f = NetworkPolicyFilter(policy_check_fn=fake_check, audit_writer=writer)
    rec = f.check(host="api.example.com", run_id="run-42", trace_id="trace-xyz")
    assert rec.run_id == "run-42"
    assert rec.trace_id == "trace-xyz"


def test_network_audit_record_jsonl_roundtrip():
    rec = NetworkAuditRecord(
        ts="2026-05-28T20:00:00+00:00",
        run_id="r",
        trace_id="t",
        tool_name="vault.search",
        host="api.example.com",
        protocol="https",
        method="GET",
        decision="allow",
        matched_rules=("rule:a", "rule:b"),
        justification=None,
        blocked=False,
    )
    payload = json.loads(rec.to_jsonl())
    assert payload["host"] == "api.example.com"
    assert payload["matched_rules"] == ["rule:a", "rule:b"]
    assert payload["blocked"] is False


# ---------------------------------------------------------------------------
# Singleton
# ---------------------------------------------------------------------------


def test_default_filter_is_singleton():
    f1 = get_default_network_policy_filter()
    f2 = get_default_network_policy_filter()
    assert f1 is f2


def test_reset_default_filter_creates_new_instance():
    f1 = get_default_network_policy_filter()
    reset_default_network_policy_filter()
    f2 = get_default_network_policy_filter()
    assert f1 is not f2
