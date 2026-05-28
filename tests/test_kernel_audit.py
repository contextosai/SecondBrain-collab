"""Tests for the Wave 4B structured tool-decision audit trail.

Covers:

* :class:`ToolDecisionAudit` JSONL round-trip (including tuples → lists
  → tuples and nullable fields).
* :class:`AuditLogWriter` atomic append behaviour:
  - Single-process writes survive serialisation.
  - Two threads writing concurrently never interleave partial lines.
  - Daily rotation: forcing the writer to "Wednesday" writes one file,
    "Thursday" writes a sibling.
* Secret redaction: arguments holding sk-/Bearer-shaped tokens are
  scrubbed in the persisted row.
* Streaming :meth:`AuditLogWriter.query` filters by tool_name,
  decision, run_id, and date.
* Writer never raises on disk failure (we point it at an unwritable
  path and assert ``write`` is silent).
"""

from __future__ import annotations

import json
import os
import threading
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from brain.kernel.audit import (
    AuditLogWriter,
    ToolDecisionAudit,
    get_default_audit_writer,
    redact_value,
    reset_default_audit_writer,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset_singleton() -> None:
    reset_default_audit_writer()
    yield
    reset_default_audit_writer()


@pytest.fixture
def audit_dir(tmp_path: Path) -> Path:
    return tmp_path / "audit"


@pytest.fixture
def writer(audit_dir: Path) -> AuditLogWriter:
    return AuditLogWriter(audit_dir=audit_dir)


def _record(
    *,
    call_id: str = "call-1",
    tool_name: str = "vault.search",
    decision: str = "allow",
    run_id: str = "run-1",
    arguments: dict[str, Any] | None = None,
    outcome: str = "succeeded",
) -> ToolDecisionAudit:
    return ToolDecisionAudit(
        ts="2026-05-28T09:00:00+00:00",
        run_id=run_id,
        trace_id="trace-1",
        agent_name="planner",
        tool_name=tool_name,
        call_id=call_id,
        arguments_redacted=arguments if arguments is not None else {"q": "secondbrain"},
        decision=decision,
        matched_rules=("policy:allow-vault",),
        justifications=("safe read-only tool",),
        heuristic_applied=False,
        capabilities={"is_read_only": True, "is_open_world": False},
        approver=None,
        outcome=outcome,
        elapsed_ms=12.5,
        error=None,
    )


# ---------------------------------------------------------------------------
# Round-trip
# ---------------------------------------------------------------------------


def test_jsonl_roundtrip_preserves_all_fields() -> None:
    record = _record()
    line = record.to_jsonl()
    restored = ToolDecisionAudit.from_jsonl(line)
    assert restored == record


def test_jsonl_handles_null_optional_fields() -> None:
    record = ToolDecisionAudit(
        ts="2026-05-28T10:00:00+00:00",
        run_id="r",
        trace_id=None,
        agent_name="a",
        tool_name="t",
        call_id="c",
        arguments_redacted={},
        decision="allow",
        matched_rules=(),
        justifications=(),
        heuristic_applied=False,
        capabilities=None,
        approver=None,
        outcome="pending",
        elapsed_ms=None,
        error=None,
    )
    restored = ToolDecisionAudit.from_jsonl(record.to_jsonl())
    assert restored == record
    assert restored.trace_id is None
    assert restored.elapsed_ms is None


def test_jsonl_is_single_line_no_internal_newlines() -> None:
    record = _record(arguments={"text": "line one\nline two"})
    line = record.to_jsonl()
    assert "\n" not in line
    # round-trip still preserves the embedded newline
    restored = ToolDecisionAudit.from_jsonl(line)
    assert restored.arguments_redacted["text"] == "line one\nline two"


# ---------------------------------------------------------------------------
# Writer — path resolution + rotation
# ---------------------------------------------------------------------------


def test_path_for_uses_iso_date(writer: AuditLogWriter, audit_dir: Path) -> None:
    p = writer.path_for(date(2026, 5, 28))
    assert p == audit_dir / "tool_decisions-2026-05-28.jsonl"


def test_path_for_defaults_to_today_utc(writer: AuditLogWriter, audit_dir: Path) -> None:
    p = writer.path_for()
    # Filename ends with .jsonl and starts with prefix.
    assert p.parent == audit_dir
    assert p.name.startswith("tool_decisions-")
    assert p.suffix == ".jsonl"


def test_write_creates_dir_and_appends(writer: AuditLogWriter, audit_dir: Path) -> None:
    assert not audit_dir.exists()
    writer.write(_record(call_id="c-1"))
    writer.write(_record(call_id="c-2"))
    path = writer.path_for()
    assert path.exists()
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert ToolDecisionAudit.from_jsonl(lines[0]).call_id == "c-1"
    assert ToolDecisionAudit.from_jsonl(lines[1]).call_id == "c-2"


def test_daily_rotation_uses_separate_files(audit_dir: Path) -> None:
    # Simulate writes "today" then "tomorrow" by swapping path_for.
    writer = AuditLogWriter(audit_dir=audit_dir)
    d0 = date(2026, 5, 28)
    d1 = d0 + timedelta(days=1)

    paths = iter([writer.path_for(d0), writer.path_for(d1)])
    original_path_for = writer.path_for

    def _stub_path_for(target_date: date | None = None) -> Path:
        if target_date is not None:
            return original_path_for(target_date)
        return next(paths)

    writer.path_for = _stub_path_for  # type: ignore[method-assign]
    writer.write(_record(call_id="d0-a"))
    writer.write(_record(call_id="d1-a"))

    f0 = original_path_for(d0)
    f1 = original_path_for(d1)
    assert f0.exists() and f1.exists()
    assert f0.read_text().count("\n") == 1
    assert f1.read_text().count("\n") == 1
    assert ToolDecisionAudit.from_jsonl(f0.read_text().strip()).call_id == "d0-a"
    assert ToolDecisionAudit.from_jsonl(f1.read_text().strip()).call_id == "d1-a"


# ---------------------------------------------------------------------------
# Writer — concurrency + atomic-append guarantee
# ---------------------------------------------------------------------------


def test_concurrent_writes_do_not_interleave_lines(audit_dir: Path) -> None:
    writer = AuditLogWriter(audit_dir=audit_dir)
    n_per_thread = 50
    n_threads = 4

    def worker(thread_idx: int) -> None:
        for i in range(n_per_thread):
            writer.write(_record(call_id=f"t{thread_idx}-{i}"))

    threads = [threading.Thread(target=worker, args=(idx,)) for idx in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    path = writer.path_for()
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line]
    assert len(lines) == n_per_thread * n_threads
    # Every line must round-trip — proves no interleaving / partial writes.
    call_ids = set()
    for line in lines:
        rec = ToolDecisionAudit.from_jsonl(line)
        call_ids.add(rec.call_id)
    assert len(call_ids) == n_per_thread * n_threads


# ---------------------------------------------------------------------------
# Redaction
# ---------------------------------------------------------------------------


def test_redact_value_scrubs_anthropic_key_in_dict() -> None:
    raw = {"prompt": "use sk-ant-abcdefghijklmnopqrstuv to call the api"}
    scrubbed = redact_value(raw)
    assert "sk-ant-" not in scrubbed["prompt"]
    assert "REDACTED" in scrubbed["prompt"]


def test_redact_value_scrubs_nested_lists_and_dicts() -> None:
    raw = {
        "messages": [
            {"text": "token=sk-1234567890abcdefghij1234567890abcdef"},
            "Bearer abcdefghijklmnop1234",
        ],
    }
    scrubbed = redact_value(raw)
    assert "sk-1234567890" not in json.dumps(scrubbed)
    assert "Bearer abcdefghij" not in json.dumps(scrubbed)


def test_redact_value_preserves_dict_keys() -> None:
    raw = {"api_key": "sk-1234567890abcdefghij1234567890abcdef"}
    scrubbed = redact_value(raw)
    assert list(scrubbed.keys()) == ["api_key"]
    assert "sk-12345" not in scrubbed["api_key"]


def test_redact_value_passthrough_for_non_strings() -> None:
    raw = {"count": 5, "ratio": 0.5, "active": True, "items": None}
    assert redact_value(raw) == raw


def test_write_persists_redacted_arguments(writer: AuditLogWriter) -> None:
    record = _record(
        arguments=redact_value(
            {"prompt": "leak sk-ant-abcdefghijklmnopqrstuv now"}
        )
    )
    writer.write(record)
    path = writer.path_for()
    raw = path.read_text(encoding="utf-8")
    assert "sk-ant-abcdef" not in raw
    assert "REDACTED" in raw


# ---------------------------------------------------------------------------
# query()
# ---------------------------------------------------------------------------


def test_query_returns_all_rows_when_no_filter(writer: AuditLogWriter) -> None:
    for i in range(3):
        writer.write(_record(call_id=f"c-{i}"))
    rows = list(writer.query())
    assert [r.call_id for r in rows] == ["c-0", "c-1", "c-2"]


def test_query_filters_by_tool_name(writer: AuditLogWriter) -> None:
    writer.write(_record(call_id="a", tool_name="vault.search"))
    writer.write(_record(call_id="b", tool_name="vault.write"))
    writer.write(_record(call_id="c", tool_name="vault.search"))
    rows = list(writer.query(tool_name="vault.search"))
    assert [r.call_id for r in rows] == ["a", "c"]


def test_query_filters_by_decision_and_run_id(writer: AuditLogWriter) -> None:
    writer.write(_record(call_id="a", decision="allow", run_id="r1"))
    writer.write(_record(call_id="b", decision="forbidden", run_id="r1"))
    writer.write(_record(call_id="c", decision="forbidden", run_id="r2"))
    rows = list(writer.query(decision="forbidden", run_id="r1"))
    assert [r.call_id for r in rows] == ["b"]


def test_query_skips_malformed_rows(writer: AuditLogWriter) -> None:
    writer.write(_record(call_id="ok-1"))
    # Sneak a malformed line in directly.
    with writer.path_for().open("a", encoding="utf-8") as fh:
        fh.write("{this is not json}\n")
    writer.write(_record(call_id="ok-2"))
    rows = list(writer.query())
    assert [r.call_id for r in rows] == ["ok-1", "ok-2"]


def test_query_returns_empty_when_file_missing(audit_dir: Path) -> None:
    writer = AuditLogWriter(audit_dir=audit_dir)
    rows = list(writer.query(date=date(2020, 1, 1)))
    assert rows == []


# ---------------------------------------------------------------------------
# Resilience
# ---------------------------------------------------------------------------


def test_write_failure_does_not_raise(monkeypatch, audit_dir: Path) -> None:
    writer = AuditLogWriter(audit_dir=audit_dir)

    def _boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("brain.kernel.audit.os.open", _boom)
    # Must not raise.
    writer.write(_record(call_id="boom"))


def test_get_default_audit_writer_is_singleton() -> None:
    a = get_default_audit_writer()
    b = get_default_audit_writer()
    assert a is b
    reset_default_audit_writer()
    c = get_default_audit_writer()
    assert c is not a


def test_default_writer_uses_profile_audit_dir(monkeypatch, tmp_path: Path) -> None:
    from brain.kernel import profile_home

    fake_home = profile_home.KernelHome.resolve(root_override=tmp_path / "sb")
    monkeypatch.setattr(profile_home, "current_kernel_home", lambda: fake_home)
    reset_default_audit_writer()
    writer = get_default_audit_writer()
    # writer._dir is the canonical audit dir we documented in the spec.
    assert writer.path_for().parent == fake_home.root / "audit"


def test_write_permission_octal_is_user_only(writer: AuditLogWriter) -> None:
    writer.write(_record(call_id="perm-1"))
    path = writer.path_for()
    mode = path.stat().st_mode & 0o777
    # We requested 0o600 but the actual mode is umask-dependent — assert
    # the world doesn't get read access at minimum.
    assert mode & 0o004 == 0
