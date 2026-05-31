"""Tests for Wave 5E — the self-grading harness audit."""

from __future__ import annotations

from brain.kernel.harness_audit import (
    CONTROLS,
    ControlSpec,
    ControlStatus,
    Outcome,
    Severity,
    run_harness_audit,
)


def test_audit_covers_forty_controls_with_unique_ids():
    ids = [c.id for c in CONTROLS]
    assert len(CONTROLS) == 40
    assert len(set(ids)) == 40
    assert set(ids) == set(range(1, 41))


def test_audit_runs_and_grades_every_control():
    rep = run_harness_audit()
    assert rep.total == 40
    assert rep.passed + rep.partial + rep.failed == 40
    assert 0.0 <= rep.score <= 1.0


def test_every_outcome_is_rolled_up():
    rep = run_harness_audit()
    assert {ro.outcome for ro in rep.rollups} == set(Outcome)


def test_wave5_subsystems_pass():
    """The capabilities Wave 5 shipped should grade PASS, not fail."""
    rep = run_harness_audit()
    by_id = {r.id: r for r in rep.results}
    # autonomy (5C), idempotency/MutationRef (5A), rollback/recovery (5B-2),
    # tool risk class incl. ReversalSpec (5A), fallback playbook (5B-1)
    for cid in (2, 24, 37, 17, 34):
        assert by_id[cid].status is ControlStatus.PASS, by_id[cid]


def test_score_weighting_pass_partial_fail():
    controls = (
        ControlSpec(1, "a", Outcome.OBSERVABLE, Severity.P2, lambda: (ControlStatus.PASS, "")),
        ControlSpec(2, "b", Outcome.OBSERVABLE, Severity.P2, lambda: (ControlStatus.PARTIAL, "")),
        ControlSpec(3, "c", Outcome.OBSERVABLE, Severity.P2, lambda: (ControlStatus.FAIL, "")),
    )
    rep = run_harness_audit(controls)
    # (1 + 0.5 + 0) / 3
    assert abs(rep.score - 0.5) < 1e-9
    assert rep.rollups[0].outcome is Outcome.OBSERVABLE
    assert abs(rep.rollups[0].score - 0.5) < 1e-9


def test_p0_failure_is_a_blocker():
    controls = (
        ControlSpec(
            1,
            "critical",
            Outcome.TOOL_CONTROLLED,
            Severity.P0,
            lambda: (ControlStatus.FAIL, "absent"),
        ),
        ControlSpec(
            2, "minor", Outcome.TOOL_CONTROLLED, Severity.P2, lambda: (ControlStatus.FAIL, "absent")
        ),
    )
    rep = run_harness_audit(controls)
    blockers = rep.blockers()
    assert [b.name for b in blockers] == ["critical"]


def test_broken_probe_degrades_to_fail_not_crash():
    def _boom() -> tuple[ControlStatus, str]:
        raise RuntimeError("kaboom")

    controls = (ControlSpec(1, "x", Outcome.VALIDATED, Severity.P1, _boom),)
    rep = run_harness_audit(controls)
    assert rep.results[0].status is ControlStatus.FAIL
    assert "probe error" in rep.results[0].evidence


def test_to_dict_is_json_safe():
    import json

    rep = run_harness_audit()
    blob = json.dumps(rep.to_dict())  # must not raise
    data = json.loads(blob)
    assert data["total"] == 40
    assert len(data["controls"]) == 40
    assert {o["outcome"] for o in data["outcomes"]} == {o.value for o in Outcome}


def test_probe_wired_passes_when_referenced_in_live_gate():
    """A wired control passes only because its primitive is referenced by the
    live GovernanceGate AND the gate is constructed at a live entry point."""
    from brain.kernel.harness_audit import _gate_is_live, _probe_wired

    assert _gate_is_live() is True  # gate constructed in chat_runtime / cli.chat
    status, evidence = _probe_wired(
        "brain.kernel.agent_charter", "AgentCharter", gate_token="AgentCharter"
    )()
    assert status is ControlStatus.PASS
    assert "live GovernanceGate" in evidence


def test_probe_wired_partial_when_built_but_not_wired():
    """The key upgrade: a real, importable capability that is NOT referenced by
    the live gate scores PARTIAL — the 'built but bypassed' gap a presence-only
    probe would wrongly pass."""
    from brain.kernel.harness_audit import _probe_wired

    status, evidence = _probe_wired(
        "brain.kernel.agent_charter",
        "AgentCharter",
        gate_token="a_symbol_not_in_the_live_gate_xyz",
    )()
    assert status is ControlStatus.PARTIAL
    assert "not enforced on the live agent path" in evidence


def test_probe_wired_fails_when_absent():
    from brain.kernel.harness_audit import _probe_wired

    status, _ = _probe_wired(
        "brain.kernel.agent_charter", "NoSuchSymbol", gate_token="AgentCharter"
    )()
    assert status is ControlStatus.FAIL
