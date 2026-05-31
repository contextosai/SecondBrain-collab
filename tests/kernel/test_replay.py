"""Tests for replay packets (audit #36)."""

from __future__ import annotations

import pytest

from brain.kernel.items import ToolCallItem, ToolOutputItem
from brain.kernel.replay import (
    PinnedToolProvider,
    ReplayPacket,
    capture_replay_packet,
    verify_replay,
)
from brain.kernel.run_result import RunResult


def _run(final="done", calls=()):
    items = []
    for i, (tool, output) in enumerate(calls):
        cid = f"c{i}"
        items.append(ToolCallItem(agent_name="a", tool_name=tool, call_id=cid))
        items.append(
            ToolOutputItem(agent_name="a", tool_name=tool, output=output, success=True, call_id=cid)
        )
    return RunResult(final_output=final, items=items)


def _packet():
    res = _run("refund issued", [("orders.read", {"ok": True}), ("pay.refund", {"id": "r1"})])
    return capture_replay_packet(
        run_id="run_1",
        input="refund my order",
        result=res,
        context_snapshot_hash="sha256:ctx",
        versions={"model": "opus", "pack": "v2"},
        created_at="2026-01-01T00:00:00+00:00",
    )


# ---------------------------------------------------------------------------
# Capture
# ---------------------------------------------------------------------------


def test_capture_pins_inputs_outputs_trajectory_versions():
    p = _packet()
    assert p.input == "refund my order"
    assert p.context_snapshot_hash == "sha256:ctx"
    assert p.tool_outputs == {"c0": {"ok": True}, "c1": {"id": "r1"}}
    assert p.trajectory == [("orders.read", "c0"), ("pay.refund", "c1")]
    assert p.final_output == "refund issued"
    assert p.versions == {"model": "opus", "pack": "v2"}
    assert p.created_at == "2026-01-01T00:00:00+00:00"


def test_round_trip_serialization():
    p = _packet()
    p2 = ReplayPacket.from_dict(p.to_dict())
    assert p2 == p
    assert p2.trajectory_hash() == p.trajectory_hash()
    assert p2.output_hash() == p.output_hash()


# ---------------------------------------------------------------------------
# Pinned provider — no live effects
# ---------------------------------------------------------------------------


def test_pinned_provider_serves_recorded_outputs():
    p = _packet()
    provider = PinnedToolProvider(p)
    assert provider.output_for("c1") == {"id": "r1"}
    assert provider.served == ["c1"]
    assert "c0" in provider


def test_pinned_provider_raises_on_unknown_call():
    provider = PinnedToolProvider(_packet())
    with pytest.raises(KeyError):
        provider.output_for("c_missing")


# ---------------------------------------------------------------------------
# Verify
# ---------------------------------------------------------------------------


def test_identical_rerun_reproduces():
    p = _packet()
    rerun = _run("refund issued", [("orders.read", {"ok": True}), ("pay.refund", {"id": "r1"})])
    v = verify_replay(p, rerun, versions={"model": "opus", "pack": "v2"})
    assert v.reproduced
    assert v.output_match and v.trajectory_match and v.versions_match
    assert v.reasons == []


def test_diverged_output_is_not_reproduced():
    p = _packet()
    rerun = _run("refund DENIED", [("orders.read", {"ok": True}), ("pay.refund", {"id": "r1"})])
    v = verify_replay(p, rerun)
    assert not v.reproduced
    assert not v.output_match
    assert "final output diverged" in v.reasons


def test_diverged_trajectory_is_not_reproduced():
    p = _packet()
    rerun = _run("refund issued", [("pay.refund", {"id": "r1"})])  # skipped orders.read
    v = verify_replay(p, rerun)
    assert not v.reproduced
    assert not v.trajectory_match
    assert "tool trajectory diverged" in v.reasons


def test_version_drift_is_a_divergence_even_if_output_matches():
    p = _packet()
    rerun = _run("refund issued", [("orders.read", {"ok": True}), ("pay.refund", {"id": "r1"})])
    v = verify_replay(p, rerun, versions={"model": "haiku", "pack": "v2"})
    assert not v.reproduced
    assert v.output_match and v.trajectory_match
    assert not v.versions_match
    assert "release versions diverged" in v.reasons


def test_versions_not_checked_when_omitted():
    p = _packet()
    rerun = _run("refund issued", [("orders.read", {"ok": True}), ("pay.refund", {"id": "r1"})])
    v = verify_replay(p, rerun)  # no versions arg
    assert v.reproduced
    assert v.versions_match is True


def test_diverged_tool_output_is_not_reproduced():
    """Regression: a changed tool output must break reproduction even when the
    final output and trajectory are unchanged."""
    p = _packet()
    rerun = _run("refund issued", [("orders.read", {"ok": False}), ("pay.refund", {"id": "r1"})])
    v = verify_replay(p, rerun)
    assert v.output_match and v.trajectory_match  # these still match
    assert not v.tool_outputs_match
    assert not v.reproduced
    assert "tool outputs diverged" in v.reasons
