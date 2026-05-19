"""Tests for the file-based task bridge (brain.bridge)."""

from __future__ import annotations

import json
import time
from pathlib import Path

from brain.bridge import (
    DEDUPED_MARKER,
    ResultEnvelope,
    TaskBridge,
    TaskEnvelope,
    TaskPriority,
    default_priority_for_source,
    parse_result_markers,
)
from brain.bridge.envelope import parse_task_filename


# ── priority & envelope ─────────────────────────────────────────────


def test_priority_parse_known_values() -> None:
    assert TaskPriority.parse("urgent") is TaskPriority.URGENT
    assert TaskPriority.parse("NORMAL") is TaskPriority.NORMAL
    assert TaskPriority.parse(" low ") is TaskPriority.LOW


def test_priority_parse_unknown_falls_back_to_default() -> None:
    assert TaskPriority.parse("emergency") is TaskPriority.NORMAL
    assert TaskPriority.parse(None, default=TaskPriority.LOW) is TaskPriority.LOW


def test_priority_sort_prefix_orders_urgent_first() -> None:
    prefixes = sorted(p.sort_prefix for p in TaskPriority)
    assert prefixes[0].endswith("urgent")
    assert prefixes[-1].endswith("low")


def test_default_priority_for_source_known_and_unknown() -> None:
    assert default_priority_for_source("voice") is TaskPriority.URGENT
    assert default_priority_for_source("cron") is TaskPriority.LOW
    assert default_priority_for_source("brand-new-channel") is TaskPriority.NORMAL


def test_task_envelope_new_assigns_id_and_metadata() -> None:
    env = TaskEnvelope.new("write a haiku", source="cli", metadata={"k": 1})
    assert env.id.startswith("task-")
    assert env.task == "write a haiku"
    assert env.metadata == {"k": 1}
    assert env.priority is TaskPriority.NORMAL


def test_task_envelope_new_invalid_tier_falls_back() -> None:
    env = TaskEnvelope.new("x", source="cli", access_tier="nonsense")
    assert env.access_tier == "other"


def test_envelope_filename_round_trip() -> None:
    env = TaskEnvelope.new("hello", source="cli", priority=TaskPriority.URGENT)
    fn = env.filename()
    parsed = parse_task_filename(fn)
    assert parsed is not None
    assert parsed[1] == env.id
    assert parsed[0].endswith("urgent")


def test_envelope_dict_round_trip() -> None:
    env = TaskEnvelope.new(
        "hello",
        source="cli",
        priority=TaskPriority.URGENT,
        channel_id="x",
        user_id="u",
        access_tier="team",
        metadata={"a": 1},
    )
    restored = TaskEnvelope.from_dict(env.to_dict())
    assert restored.id == env.id
    assert restored.task == env.task
    assert restored.priority is env.priority
    assert restored.access_tier == "team"
    assert restored.metadata == {"a": 1}


# ── markers ─────────────────────────────────────────────────────────


def test_parse_marker_dedup() -> None:
    parsed = parse_result_markers("[deduped: task-99-aa] body still there")
    assert parsed.deduped_with == "task-99-aa"
    assert parsed.text == "body still there"
    assert parsed.should_deliver is False


def test_parse_marker_no_send() -> None:
    parsed = parse_result_markers("[no-send]")
    assert parsed.no_send is True
    assert parsed.text == ""
    assert parsed.should_deliver is False


def test_parse_marker_replied() -> None:
    parsed = parse_result_markers("[REPLIED] something")
    assert parsed.already_replied is True
    assert parsed.text == "something"


def test_parse_marker_file_attachments_chain() -> None:
    parsed = parse_result_markers("[file: /a.png][attach: /b.png]\ndone")
    assert parsed.attachments == ["/a.png", "/b.png"]
    assert parsed.text == "done"
    assert parsed.should_deliver is True


def test_parse_marker_unknown_kept_for_audit() -> None:
    parsed = parse_result_markers("[meta: weird]actual")
    assert parsed.unknown_markers == [("meta", "weird")]
    assert parsed.text == "actual"


def test_parse_no_marker_passes_through() -> None:
    parsed = parse_result_markers("plain body")
    assert parsed.text == "plain body"
    assert parsed.should_deliver is True


# ── store ───────────────────────────────────────────────────────────


def _make_bridge(tmp_path: Path) -> TaskBridge:
    return TaskBridge(tmp_path)


def test_submit_writes_task_file(tmp_path: Path) -> None:
    bridge = _make_bridge(tmp_path)
    env = TaskEnvelope.new("hello", source="cli")
    path = bridge.submit(env)
    assert path.exists()
    data = json.loads(path.read_text())
    assert data["id"] == env.id


def test_list_pending_orders_urgent_before_normal_before_low(tmp_path: Path) -> None:
    bridge = _make_bridge(tmp_path)
    low = TaskEnvelope.new("low", source="cli", priority=TaskPriority.LOW)
    urg = TaskEnvelope.new("urg", source="cli", priority=TaskPriority.URGENT)
    norm = TaskEnvelope.new("norm", source="cli", priority=TaskPriority.NORMAL)
    bridge.submit(low)
    bridge.submit(urg)
    bridge.submit(norm)
    pending = bridge.list_pending()
    assert [e.priority for e in pending] == [
        TaskPriority.URGENT,
        TaskPriority.NORMAL,
        TaskPriority.LOW,
    ]


def test_list_pending_within_same_priority_orders_by_mtime(tmp_path: Path) -> None:
    bridge = _make_bridge(tmp_path)
    a = TaskEnvelope.new("a", source="cli")
    b = TaskEnvelope.new("b", source="cli")
    bridge.submit(a)
    time.sleep(0.01)
    bridge.submit(b)
    pending = bridge.list_pending()
    assert [e.id for e in pending] == [a.id, b.id]


def test_claim_moves_to_in_progress(tmp_path: Path) -> None:
    bridge = _make_bridge(tmp_path)
    env = TaskEnvelope.new("x", source="cli")
    bridge.submit(env)
    claimed = bridge.claim(env.id)
    assert claimed is not None and claimed.id == env.id
    assert bridge.list_pending() == []
    assert any(bridge.paths.in_progress.iterdir())


def test_claim_returns_none_when_already_claimed(tmp_path: Path) -> None:
    bridge = _make_bridge(tmp_path)
    env = TaskEnvelope.new("x", source="cli")
    bridge.submit(env)
    bridge.claim(env.id)
    assert bridge.claim(env.id) is None


def test_release_moves_back_to_pending(tmp_path: Path) -> None:
    bridge = _make_bridge(tmp_path)
    env = TaskEnvelope.new("x", source="cli")
    bridge.submit(env)
    bridge.claim(env.id)
    assert bridge.release(env.id) is True
    pending = bridge.list_pending()
    assert [e.id for e in pending] == [env.id]


def test_complete_writes_result_and_archives_task(tmp_path: Path) -> None:
    bridge = _make_bridge(tmp_path)
    env = TaskEnvelope.new("x", source="cli")
    bridge.submit(env)
    res = ResultEnvelope(task_id=env.id, body="done", status="completed")
    out_path = bridge.complete(env.id, res)
    assert out_path.exists()
    assert bridge.list_pending() == []
    assert any(bridge.paths.archive.iterdir())
    fetched = bridge.read_result(env.id)
    assert fetched is not None and fetched.body == "done"


def test_complete_without_pending_still_writes_result(tmp_path: Path) -> None:
    bridge = _make_bridge(tmp_path)
    res = ResultEnvelope(task_id="task-noop-0001", body="reply")
    bridge.complete("task-noop-0001", res)
    fetched = bridge.read_result("task-noop-0001")
    assert fetched is not None and fetched.body == "reply"


def test_find_locates_envelope_in_either_dir(tmp_path: Path) -> None:
    bridge = _make_bridge(tmp_path)
    env = TaskEnvelope.new("x", source="cli")
    bridge.submit(env)
    assert bridge.find(env.id) is not None
    bridge.claim(env.id)
    assert bridge.find(env.id) is not None


def test_purge_archive_respects_age(tmp_path: Path) -> None:
    bridge = _make_bridge(tmp_path)
    env = TaskEnvelope.new("x", source="cli")
    bridge.submit(env)
    bridge.complete(env.id, ResultEnvelope(task_id=env.id, body="ok"))
    archived = list(bridge.paths.archive.glob("*.task.json"))
    assert len(archived) == 1
    # Nothing should be removed when the cutoff is far in the past.
    assert bridge.purge_archive(older_than_seconds=3600) == 0
    # Backdate so it is older than the cutoff.
    old = time.time() - 7200
    import os

    for p in archived:
        os.utime(p, (old, old))
    assert bridge.purge_archive(older_than_seconds=3600) == 1


def test_dedup_marker_round_trip_in_result(tmp_path: Path) -> None:
    bridge = _make_bridge(tmp_path)
    env = TaskEnvelope.new("dup", source="cli")
    bridge.submit(env)
    res = ResultEnvelope(
        task_id=env.id,
        body=f"[{DEDUPED_MARKER}: task-other-id] canonical reply elsewhere",
        status="deduped",
    )
    bridge.complete(env.id, res)
    fetched = bridge.read_result(env.id)
    assert fetched is not None
    parsed = parse_result_markers(fetched.body)
    assert parsed.deduped_with == "task-other-id"
    assert parsed.should_deliver is False
