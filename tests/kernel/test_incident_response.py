"""Tests for incident response — severity matrix + kill switch (audit #38)."""

from __future__ import annotations

from brain.kernel.incident_response import (
    IncidentSeverity,
    KillSwitch,
    default_runbook,
)


def test_severity_ordering():
    assert IncidentSeverity.SEV0 < IncidentSeverity.SEV1 < IncidentSeverity.SEV3


def test_runbook_covers_all_severities_with_owner_and_channel():
    rb = default_runbook()
    assert rb.severities() == [
        IncidentSeverity.SEV0,
        IncidentSeverity.SEV1,
        IncidentSeverity.SEV2,
        IncidentSeverity.SEV3,
    ]
    sev0 = rb.entry_for(IncidentSeverity.SEV0)
    assert sev0.owner and sev0.channel and sev0.steps
    # higher severity => tighter SLA
    assert sev0.response_sla_min < rb.entry_for(IncidentSeverity.SEV3).response_sla_min


def test_kill_switch_scoped():
    ks = KillSwitch()
    assert ks.is_blocked("pay.refund") is False
    ks.engage("pay.refund")
    assert ks.is_blocked("pay.refund") is True
    assert ks.is_blocked("vault.read") is False
    ks.disengage("pay.refund")
    assert ks.is_blocked("pay.refund") is False


def test_global_kill_switch_blocks_everything():
    ks = KillSwitch()
    ks.engage("*")
    assert ks.is_blocked("anything") is True
    assert ks.is_blocked("pay.refund") is True
    assert ks.engaged_scopes() == ["*"]


def test_is_engaged_vs_is_blocked():
    ks = KillSwitch()
    ks.engage("*")
    # is_engaged is exact-scope; is_blocked honors the global switch
    assert ks.is_engaged("pay.refund") is False
    assert ks.is_blocked("pay.refund") is True
