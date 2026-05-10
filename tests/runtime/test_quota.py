from __future__ import annotations

from types import SimpleNamespace

from brain.runtime.quota import QuotaLedger, QuotaManager, QuotaPolicy, UsageBreakdown


def test_quota_allows_usage_below_threshold() -> None:
    manager = QuotaManager(QuotaPolicy(max_session_tokens=100, max_cost_usd=1.0))
    ledger = QuotaLedger.from_usage(UsageBreakdown(input_tokens=10, output_tokens=5))

    decision = manager.evaluate(ledger)

    assert decision.status == "allowed"
    assert decision.allowed is True
    assert decision.budget["remaining_session_tokens"] == 85


def test_quota_warns_near_token_threshold() -> None:
    manager = QuotaManager(QuotaPolicy(max_session_tokens=100, warn_at_pct=80))
    ledger = QuotaLedger.from_usage(UsageBreakdown(input_tokens=60, output_tokens=20))

    decision = manager.evaluate(ledger)

    assert decision.status == "warned"
    assert decision.warnings[0]["code"] == "token_budget_warning"


def test_quota_requires_approval_at_hard_token_threshold() -> None:
    manager = QuotaManager(QuotaPolicy(max_session_tokens=100, enforcement_mode="approval"))
    ledger = QuotaLedger.from_usage(UsageBreakdown(input_tokens=90, output_tokens=10))

    decision = manager.evaluate(ledger)

    assert decision.status == "approval_required"
    assert decision.requires_approval is True
    assert decision.breaches[0]["code"] == "token_budget"
    assert decision.fingerprint


def test_quota_pause_mode_pauses_at_hard_threshold() -> None:
    manager = QuotaManager(QuotaPolicy(max_session_tokens=100, enforcement_mode="pause"))
    ledger = QuotaLedger.from_usage(UsageBreakdown(input_tokens=101))

    decision = manager.evaluate(ledger)

    assert decision.status == "paused"


def test_quota_respects_approved_fingerprint() -> None:
    manager = QuotaManager(QuotaPolicy(max_session_tokens=100, enforcement_mode="approval"))
    ledger = QuotaLedger.from_usage(UsageBreakdown(input_tokens=101))
    first = manager.evaluate(ledger)

    second = manager.evaluate(ledger, approved_fingerprints={first.fingerprint})

    assert first.status == "approval_required"
    assert second.status == "allowed"
    assert second.breaches == []


def test_quota_tracks_cache_aware_cost_from_payload_events() -> None:
    events = [
        SimpleNamespace(
            type="usage",
            payload={
                "input_tokens": 10,
                "output_tokens": 5,
                "cache_read_input_tokens": 7,
                "cache_creation_input_tokens": 3,
                "estimated_cost_usd": 0.25,
                "provider": "anthropic",
                "model": "claude-sonnet-4-6",
            },
        ),
        SimpleNamespace(type="completed", payload={"input_tokens": 1, "output_tokens": 2}),
    ]

    ledger = QuotaLedger.from_events(events, session_id="sess")

    assert ledger.usage.input_tokens == 10
    assert ledger.usage.output_tokens == 5
    assert ledger.usage.cache_read_tokens == 7
    assert ledger.usage.cache_creation_tokens == 3
    assert ledger.usage.effective_cost_usd == 0.25
    assert ledger.budget_payload()["total_tokens"] == 15


def test_context_pressure_requires_approval_at_context_threshold() -> None:
    manager = QuotaManager(QuotaPolicy(max_context_usage_pct=95))
    ledger = QuotaLedger.from_usage(
        UsageBreakdown(),
        context_tokens=950,
        context_usage_pct=95,
    )

    decision = manager.evaluate(ledger)

    assert decision.status == "approval_required"
    assert decision.breaches[0]["code"] == "context_budget"
