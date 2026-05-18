"""Tests for the friction detector (brain.friction)."""

from __future__ import annotations

import os
import time
from pathlib import Path

from brain.bridge import TaskBridge, TaskEnvelope, TaskPriority
from brain.friction import FrictionFinding, Severity, available_probes
from brain.friction.detector import (
    FrictionScanner,
    ProbeContext,
    probe_heartbeat_stale,
    probe_old_open_loops,
    probe_stale_bridge_tasks,
    probe_stale_inprogress,
)
from brain.runtime.heartbeat import alive_path, write_heartbeat


def _ctx(state_dir: Path, vault_dir: Path) -> ProbeContext:
    return ProbeContext(state_dir=state_dir, vault_dir=vault_dir)


def test_available_probes_includes_builtin_set() -> None:
    probes = available_probes()
    assert "bridge.pending" in probes
    assert "vault.open_loops" in probes
    assert "daemon.heartbeat_stale" in probes
    assert "questions.aged" in probes
    assert "activity.silence" in probes


def test_probe_pending_questions_flags_aged(tmp_path: Path) -> None:
    """High-severity finding when a question has been open >72h."""
    from datetime import datetime, timedelta, timezone
    import json as _json

    from brain.friction.detector import probe_aged_pending_questions
    from brain.runtime.pending_questions import ask, question_path

    record = ask(tmp_path, "decide?", source="cli")
    # Backdate to 80h ago.
    p = question_path(tmp_path, record.id)
    payload = _json.loads(p.read_text())
    payload["ts"] = (datetime.now(timezone.utc) - timedelta(hours=80)).isoformat()
    p.write_text(_json.dumps(payload), encoding="utf-8")

    findings = probe_aged_pending_questions(_ctx(tmp_path, tmp_path / "vault"))
    severities = {f.probe: f.severity for f in findings}
    assert severities.get("questions.aged_high") is Severity.HIGH


def test_probe_owner_silence_high_severity_after_week(tmp_path: Path) -> None:
    from datetime import datetime, timedelta, timezone

    from brain.friction.detector import probe_owner_silence
    from brain.runtime.owner_activity import record_activity

    past = datetime.now(timezone.utc) - timedelta(days=8)
    record_activity(tmp_path, "cli", ts=past)
    findings = probe_owner_silence(_ctx(tmp_path, tmp_path / "vault"))
    assert findings and findings[0].severity is Severity.HIGH


def test_probe_owner_silence_quiet_when_recent(tmp_path: Path) -> None:
    from brain.friction.detector import probe_owner_silence
    from brain.runtime.owner_activity import record_activity

    record_activity(tmp_path, "cli")
    findings = probe_owner_silence(_ctx(tmp_path, tmp_path / "vault"))
    assert findings == []


def test_probe_owner_silence_no_record_returns_info(tmp_path: Path) -> None:
    from brain.friction.detector import probe_owner_silence

    findings = probe_owner_silence(_ctx(tmp_path, tmp_path / "vault"))
    assert findings and findings[0].severity is Severity.INFO


def test_severity_filter_keeps_only_above_min() -> None:
    findings = [
        FrictionFinding("a", Severity.INFO, "low"),
        FrictionFinding("b", Severity.HIGH, "bad"),
    ]
    from brain.friction.types import FrictionReport

    rep = FrictionReport(findings=findings).filter(Severity.WARNING)
    assert [f.probe for f in rep.findings] == ["b"]


def test_probe_pending_returns_finding_when_tasks_present(tmp_path: Path) -> None:
    bridge = TaskBridge(tmp_path)
    bridge.submit(TaskEnvelope.new("hi", source="cli"))
    findings = probe_stale_bridge_tasks(_ctx(tmp_path, tmp_path / "vault"))
    summaries = [f.summary for f in findings]
    assert any("pending" in s for s in summaries)


def test_probe_pending_empty_when_no_tasks(tmp_path: Path) -> None:
    findings = probe_stale_bridge_tasks(_ctx(tmp_path, tmp_path / "vault"))
    assert findings == []


def test_probe_pending_high_severity_when_old(tmp_path: Path) -> None:
    bridge = TaskBridge(tmp_path)
    env = TaskEnvelope.new("old", source="cli")
    bridge.submit(env)
    # backdate the task file >1h
    for p in bridge.paths.tasks.glob("*.task.json"):
        backdated = time.time() - 7200
        os.utime(p, (backdated, backdated))
    findings = probe_stale_bridge_tasks(_ctx(tmp_path, tmp_path / "vault"))
    sev = {f.probe: f.severity for f in findings}
    assert sev.get("bridge.stale") is Severity.HIGH


def test_probe_stuck_inprogress_detects_old_claim(tmp_path: Path) -> None:
    bridge = TaskBridge(tmp_path)
    env = TaskEnvelope.new("x", source="cli")
    bridge.submit(env)
    bridge.claim(env.id)
    for p in bridge.paths.in_progress.glob("*.task.json"):
        old = time.time() - 1200
        os.utime(p, (old, old))
    findings = probe_stale_inprogress(_ctx(tmp_path, tmp_path / "vault"))
    assert findings and findings[0].severity is Severity.HIGH


def test_probe_stuck_inprogress_quiet_when_fresh(tmp_path: Path) -> None:
    bridge = TaskBridge(tmp_path)
    env = TaskEnvelope.new("x", source="cli")
    bridge.submit(env)
    bridge.claim(env.id)
    findings = probe_stale_inprogress(_ctx(tmp_path, tmp_path / "vault"))
    assert findings == []


def test_probe_heartbeat_stale_flags_old_heartbeat(tmp_path: Path) -> None:
    write_heartbeat(tmp_path, hostname="hostA")
    # Backdate well past stale threshold.
    apath = alive_path(tmp_path, "hostA")
    old = time.time() - 600
    os.utime(apath, (old, old))
    findings = probe_heartbeat_stale(_ctx(tmp_path, tmp_path / "vault"))
    assert findings and findings[0].severity is Severity.HIGH


def test_probe_heartbeat_stale_quiet_for_fresh(tmp_path: Path) -> None:
    write_heartbeat(tmp_path, hostname="hostA")
    findings = probe_heartbeat_stale(_ctx(tmp_path, tmp_path / "vault"))
    assert findings == []


def test_probe_open_loops_reads_vault_markers(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir(parents=True)
    note = vault / "note.md"
    note.write_text("- [ ] something to do later\n", encoding="utf-8")
    findings = probe_old_open_loops(_ctx(tmp_path / "state", vault))
    # Probe must report at least one summary line (info-level "tracked").
    assert findings


def test_scanner_runs_only_selected_probes(tmp_path: Path) -> None:
    scanner = FrictionScanner()
    rep = scanner.run(
        _ctx(tmp_path, tmp_path / "vault"),
        only=["bridge.pending"],
    )
    # No tasks were submitted, no findings expected.
    assert rep.findings == []


def test_scanner_swallows_probe_exceptions(tmp_path: Path) -> None:
    def bad_probe(ctx: ProbeContext) -> list[FrictionFinding]:
        raise RuntimeError("intentional")

    scanner = FrictionScanner(probes={"explode": bad_probe})
    rep = scanner.run(_ctx(tmp_path, tmp_path / "vault"))
    assert rep.findings == []


def test_scanner_aggregates_findings_across_probes(tmp_path: Path) -> None:
    bridge = TaskBridge(tmp_path)
    bridge.submit(TaskEnvelope.new("hi", source="cli", priority=TaskPriority.NORMAL))
    write_heartbeat(tmp_path, hostname="hostA")
    apath = alive_path(tmp_path, "hostA")
    old = time.time() - 600
    os.utime(apath, (old, old))

    scanner = FrictionScanner()
    rep = scanner.run(_ctx(tmp_path, tmp_path / "vault"))
    probes_seen = {f.probe for f in rep.findings}
    assert "bridge.pending" in probes_seen
    assert "daemon.heartbeat_stale" in probes_seen


def test_report_to_dict_is_json_safe(tmp_path: Path) -> None:
    import json as _json

    bridge = TaskBridge(tmp_path)
    bridge.submit(TaskEnvelope.new("hi", source="cli"))
    scanner = FrictionScanner()
    rep = scanner.run(_ctx(tmp_path, tmp_path / "vault"))
    payload = rep.to_dict()
    encoded = _json.dumps(payload)
    assert "findings" in encoded
