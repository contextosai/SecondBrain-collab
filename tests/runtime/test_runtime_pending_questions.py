"""Tests for brain.runtime.pending_questions."""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from brain.runtime.pending_questions import (
    ANSWERED,
    CANCELLED,
    EXPIRED,
    PENDING,
    aged_open_questions,
    answer,
    ask,
    cancel,
    list_questions,
    open_questions,
    purge_resolved,
    question_path,
    read,
)


def test_ask_creates_pending_record(tmp_path: Path) -> None:
    record = ask(tmp_path, "Are we going?", source="cli")
    assert record.status == PENDING
    assert record.prompt == "Are we going?"
    assert record.source == "cli"
    assert question_path(tmp_path, record.id).exists()


def test_read_returns_record(tmp_path: Path) -> None:
    record = ask(tmp_path, "hi")
    assert read(tmp_path, record.id) is not None


def test_read_returns_none_for_missing(tmp_path: Path) -> None:
    assert read(tmp_path, "q-unknown-id") is None


def test_answer_marks_answered_and_sets_answered_at(tmp_path: Path) -> None:
    record = ask(tmp_path, "x")
    updated = answer(tmp_path, record.id, "yes")
    assert updated is not None
    assert updated.status == ANSWERED
    assert updated.answer == "yes"
    assert updated.answered_at


def test_answer_returns_none_for_unknown(tmp_path: Path) -> None:
    assert answer(tmp_path, "q-unknown-id", "no") is None


def test_answer_idempotent_only_for_pending(tmp_path: Path) -> None:
    record = ask(tmp_path, "x")
    answer(tmp_path, record.id, "first")
    # Subsequent answer must be rejected (record is no longer PENDING).
    assert answer(tmp_path, record.id, "second") is None
    final = read(tmp_path, record.id)
    assert final is not None and final.answer == "first"


def test_cancel_marks_cancelled(tmp_path: Path) -> None:
    record = ask(tmp_path, "x")
    cancelled = cancel(tmp_path, record.id, reason="stale")
    assert cancelled is not None
    assert cancelled.status == CANCELLED
    assert cancelled.metadata.get("cancel_reason") == "stale"


def test_list_questions_filters_by_status(tmp_path: Path) -> None:
    a = ask(tmp_path, "a")
    b = ask(tmp_path, "b")
    answer(tmp_path, b.id, "yes")
    pending = list_questions(tmp_path, status=PENDING)
    answered = list_questions(tmp_path, status=ANSWERED)
    assert [r.id for r in pending] == [a.id]
    assert [r.id for r in answered] == [b.id]


def test_open_questions_shortcut(tmp_path: Path) -> None:
    a = ask(tmp_path, "a")
    b = ask(tmp_path, "b")
    cancel(tmp_path, b.id)
    open_ids = [r.id for r in open_questions(tmp_path)]
    assert open_ids == [a.id]


def test_ttl_auto_expires_on_read(tmp_path: Path) -> None:
    past = datetime.now(timezone.utc) - timedelta(seconds=60)
    record = ask(tmp_path, "x", expires_at=past)
    # First call surfaces the auto-expiry and rewrites the file.
    expired = list_questions(tmp_path, include_expired=True)
    assert any(r.id == record.id and r.status == EXPIRED for r in expired)
    # Default listing hides expired entries.
    assert list_questions(tmp_path) == []


def test_aged_open_questions(tmp_path: Path) -> None:
    record = ask(tmp_path, "old")
    # Backdate ts via direct file edit.
    p = question_path(tmp_path, record.id)
    import json

    data = json.loads(p.read_text())
    data["ts"] = (datetime.now(timezone.utc) - timedelta(hours=48)).isoformat()
    p.write_text(json.dumps(data), encoding="utf-8")
    aged = aged_open_questions(tmp_path, 24 * 3600)
    assert [r.id for r in aged] == [record.id]


def test_purge_resolved_removes_old_resolved(tmp_path: Path) -> None:
    a = ask(tmp_path, "a")
    b = ask(tmp_path, "b")
    cancel(tmp_path, b.id)
    # Pending records are never purged.
    p_a = question_path(tmp_path, a.id)
    p_b = question_path(tmp_path, b.id)
    old = time.time() - 60 * 24 * 3600  # 60 days ago
    os.utime(p_a, (old, old))
    os.utime(p_b, (old, old))
    removed = purge_resolved(tmp_path, older_than_seconds=30 * 24 * 3600)
    assert removed == 1
    assert p_a.exists()  # pending kept
    assert not p_b.exists()  # cancelled removed


def test_purge_respects_age(tmp_path: Path) -> None:
    record = ask(tmp_path, "x")
    cancel(tmp_path, record.id)
    # File is fresh — purge with a high cutoff removes nothing.
    assert purge_resolved(tmp_path, older_than_seconds=3600) == 0


def test_ttl_seconds_sets_expires_at(tmp_path: Path) -> None:
    record = ask(tmp_path, "x", ttl_seconds=60)
    assert record.expires_at != ""


def test_question_id_format(tmp_path: Path) -> None:
    record = ask(tmp_path, "x")
    assert record.id.startswith("q-")
    parts = record.id.split("-")
    assert len(parts) == 3
    assert parts[1].isdigit()


def test_corrupted_file_skipped_in_listing(tmp_path: Path) -> None:
    ok = ask(tmp_path, "ok")
    bad_path = question_path(tmp_path, "q-9999999-abcd")
    bad_path.parent.mkdir(parents=True, exist_ok=True)
    bad_path.write_text("{ bad", encoding="utf-8")
    listed = list_questions(tmp_path)
    assert [r.id for r in listed] == [ok.id]
