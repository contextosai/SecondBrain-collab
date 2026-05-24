"""Tests for brain.kernel.curator.Curator + storage backends."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain.kernel.curator import (
    ArtifactUsage,
    Curator,
    CuratorConfig,
    DictUsageStore,
    JSONFileUsageStore,
)


class _Clock:
    """Manual clock so tests don't rely on wall time."""

    def __init__(self, t: float = 1_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


# ---------------------------------------------------------------------------
# DictUsageStore
# ---------------------------------------------------------------------------


class TestDictUsageStore:
    def test_round_trip(self):
        store = DictUsageStore()
        store.put(ArtifactUsage(artifact_id="a", use_count=3))
        loaded = store.get("a")
        assert loaded is not None
        assert loaded.use_count == 3

    def test_get_returns_defensive_copy(self):
        store = DictUsageStore()
        store.put(ArtifactUsage(artifact_id="a", use_count=1))
        loaded = store.get("a")
        assert loaded is not None
        loaded.use_count = 9999
        # Mutating the returned object must not affect the store.
        assert store.get("a").use_count == 1

    def test_missing_returns_none(self):
        store = DictUsageStore()
        assert store.get("missing") is None

    def test_delete(self):
        store = DictUsageStore()
        store.put(ArtifactUsage(artifact_id="a"))
        assert store.delete("a") is True
        assert store.delete("a") is False
        assert store.get("a") is None

    def test_all_lists_rows(self):
        store = DictUsageStore()
        store.put(ArtifactUsage(artifact_id="a"))
        store.put(ArtifactUsage(artifact_id="b"))
        ids = {row.artifact_id for row in store.all()}
        assert ids == {"a", "b"}


# ---------------------------------------------------------------------------
# JSONFileUsageStore
# ---------------------------------------------------------------------------


class TestJSONFileUsageStore:
    def test_round_trip_persists_to_disk(self, tmp_path: Path):
        path = tmp_path / "usage.json"
        store = JSONFileUsageStore(path)
        store.put(ArtifactUsage(artifact_id="a", use_count=4))

        # File is created on first put.
        assert path.exists()

        # Fresh instance reads what was written.
        fresh = JSONFileUsageStore(path)
        loaded = fresh.get("a")
        assert loaded is not None
        assert loaded.use_count == 4

    def test_atomic_write_via_tmp(self, tmp_path: Path):
        path = tmp_path / "u.json"
        store = JSONFileUsageStore(path)
        store.put(ArtifactUsage(artifact_id="a"))
        # No leftover .tmp once the put finishes.
        assert not path.with_suffix(path.suffix + ".tmp").exists()

    def test_missing_file_yields_empty_state(self, tmp_path: Path):
        path = tmp_path / "missing.json"
        store = JSONFileUsageStore(path)
        assert list(store.all()) == []
        assert store.get("anything") is None

    def test_malformed_file_does_not_crash(self, tmp_path: Path):
        path = tmp_path / "bad.json"
        path.write_text("{ not json", encoding="utf-8")
        store = JSONFileUsageStore(path)
        # Should treat as empty rather than raise.
        assert list(store.all()) == []

    def test_malformed_row_is_skipped(self, tmp_path: Path):
        path = tmp_path / "skipme.json"
        path.write_text(
            json.dumps({"artifacts": [{"bogus": True}, {"artifact_id": "ok"}]}),
            encoding="utf-8",
        )
        store = JSONFileUsageStore(path)
        ids = {row.artifact_id for row in store.all()}
        assert ids == {"ok"}


# ---------------------------------------------------------------------------
# Curator.mark_used
# ---------------------------------------------------------------------------


class TestMarkUsed:
    def test_first_use_creates_record(self):
        clk = _Clock()
        c = Curator(clock=clk)
        usage = c.mark_used("skill.summarise")
        assert usage.use_count == 1
        assert usage.created_at == clk.t
        assert usage.last_activity_at == clk.t
        assert usage.state == "active"

    def test_repeated_use_bumps_count(self):
        clk = _Clock()
        c = Curator(clock=clk)
        c.mark_used("a")
        clk.advance(5)
        c.mark_used("a")
        clk.advance(5)
        usage = c.mark_used("a")
        assert usage.use_count == 3
        assert usage.last_activity_at == clk.t

    def test_use_revives_stale_artifact(self):
        clk = _Clock()
        c = Curator(clock=clk, config=CuratorConfig(stale_after_s=10, archive_after_s=100))
        c.mark_used("a")
        clk.advance(20)
        c.sweep()  # → stale
        assert c.get("a").state == "stale"
        clk.advance(1)
        c.mark_used("a")
        assert c.get("a").state == "active"

    def test_use_revives_archived_artifact(self):
        clk = _Clock()
        c = Curator(clock=clk, config=CuratorConfig(stale_after_s=10, archive_after_s=20))
        c.mark_used("a")
        clk.advance(25)
        c.sweep()
        assert c.get("a").state == "archived"
        clk.advance(1)
        c.mark_used("a")
        assert c.get("a").state == "active"

    def test_revive_false_keeps_state(self):
        clk = _Clock()
        c = Curator(clock=clk, config=CuratorConfig(stale_after_s=10, archive_after_s=100))
        c.mark_used("a")
        clk.advance(20)
        c.sweep()
        c.mark_used("a", revive=False)
        assert c.get("a").state == "stale"

    def test_pin_blocks_revival_state_change(self):
        clk = _Clock()
        c = Curator(clock=clk, config=CuratorConfig(stale_after_s=10, archive_after_s=20))
        c.mark_used("a")
        c.pin("a")
        clk.advance(100)
        c.sweep()
        # Pinned artifact retains state regardless of sweep.
        assert c.get("a").state == "active"

    def test_mark_used_merges_metadata(self):
        c = Curator()
        c.mark_used("a", metadata={"source": "auto"})
        c.mark_used("a", metadata={"category": "summary"})
        usage = c.get("a")
        assert usage.metadata == {"source": "auto", "category": "summary"}


# ---------------------------------------------------------------------------
# Sweep transitions
# ---------------------------------------------------------------------------


class TestSweep:
    def _cfg(self) -> CuratorConfig:
        return CuratorConfig(
            stale_after_s=10,
            archive_after_s=30,
            sweep_interval_s=5,
        )

    def test_idle_active_becomes_stale(self):
        clk = _Clock()
        c = Curator(clock=clk, config=self._cfg())
        c.mark_used("a")
        clk.advance(15)
        rpt = c.sweep()
        assert rpt.transitioned_to_stale == ["a"]
        assert rpt.transitioned_to_archived == []
        assert c.get("a").state == "stale"

    def test_idle_long_enough_jumps_to_archived(self):
        clk = _Clock()
        c = Curator(clock=clk, config=self._cfg())
        c.mark_used("a")
        clk.advance(60)
        rpt = c.sweep()
        # Should go straight to archived (archive_after takes priority).
        assert rpt.transitioned_to_archived == ["a"]
        assert rpt.transitioned_to_stale == []
        assert c.get("a").state == "archived"

    def test_stale_then_archived_across_sweeps(self):
        clk = _Clock()
        c = Curator(clock=clk, config=self._cfg())
        c.mark_used("a")
        clk.advance(15)
        c.sweep()
        assert c.get("a").state == "stale"
        clk.advance(20)
        rpt = c.sweep()
        assert rpt.transitioned_to_archived == ["a"]
        assert c.get("a").state == "archived"

    def test_recently_used_not_transitioned(self):
        clk = _Clock()
        c = Curator(clock=clk, config=self._cfg())
        c.mark_used("a")
        clk.advance(5)
        rpt = c.sweep()
        assert rpt.transitioned_to_stale == []
        assert rpt.transitioned_to_archived == []
        assert c.get("a").state == "active"

    def test_pinned_artifact_never_transitions(self):
        clk = _Clock()
        c = Curator(clock=clk, config=self._cfg())
        c.mark_used("a")
        c.pin("a")
        clk.advance(1_000_000)
        rpt = c.sweep()
        assert rpt.skipped_pinned == 1
        assert rpt.transitioned_to_stale == []
        assert rpt.transitioned_to_archived == []
        assert c.get("a").state == "active"

    def test_report_examined_count(self):
        clk = _Clock()
        c = Curator(clock=clk, config=self._cfg())
        c.mark_used("a")
        c.mark_used("b")
        c.mark_used("c")
        rpt = c.sweep()
        assert rpt.examined == 3


# ---------------------------------------------------------------------------
# maybe_sweep throttling
# ---------------------------------------------------------------------------


class TestMaybeSweep:
    def test_first_call_runs(self):
        clk = _Clock()
        c = Curator(clock=clk, config=CuratorConfig(sweep_interval_s=100))
        c.mark_used("a")
        rpt = c.maybe_sweep()
        assert rpt.skipped_throttled is False

    def test_second_call_within_interval_skips(self):
        clk = _Clock()
        c = Curator(clock=clk, config=CuratorConfig(sweep_interval_s=100))
        c.maybe_sweep()
        clk.advance(50)
        rpt = c.maybe_sweep()
        assert rpt.skipped_throttled is True
        assert rpt.examined == 0

    def test_call_after_interval_runs_again(self):
        clk = _Clock()
        c = Curator(
            clock=clk,
            config=CuratorConfig(stale_after_s=10, archive_after_s=20, sweep_interval_s=100),
        )
        c.mark_used("a")
        c.maybe_sweep()
        clk.advance(150)
        rpt = c.maybe_sweep()
        assert rpt.skipped_throttled is False
        assert rpt.transitioned_to_archived == ["a"]


# ---------------------------------------------------------------------------
# list + filter
# ---------------------------------------------------------------------------


class TestListAndFilter:
    def test_list_filters_by_state(self):
        c = Curator()
        c.mark_used("a")
        c.set_state("b", "archived")
        c.mark_used("c")
        active_ids = {u.artifact_id for u in c.list(state="active")}
        archived_ids = {u.artifact_id for u in c.list(state="archived")}
        assert active_ids == {"a", "c"}
        assert archived_ids == {"b"}

    def test_list_filters_by_pinned(self):
        c = Curator()
        c.mark_used("a")
        c.mark_used("b")
        c.pin("b")
        pinned = [u.artifact_id for u in c.list(pinned=True)]
        unpinned = [u.artifact_id for u in c.list(pinned=False)]
        assert pinned == ["b"]
        assert unpinned == ["a"]


# ---------------------------------------------------------------------------
# Config validation
# ---------------------------------------------------------------------------


class TestConfigValidation:
    def test_archive_must_be_geq_stale(self):
        with pytest.raises(ValueError):
            CuratorConfig(stale_after_s=100, archive_after_s=50)

    def test_negative_window_rejected(self):
        with pytest.raises(ValueError):
            CuratorConfig(stale_after_s=-1)


# ---------------------------------------------------------------------------
# Persistence integration
# ---------------------------------------------------------------------------


class TestPersistenceIntegration:
    def test_curator_state_survives_restart(self, tmp_path: Path):
        path = tmp_path / "u.json"
        clk = _Clock()
        store = JSONFileUsageStore(path)
        c1 = Curator(
            store=store, clock=clk, config=CuratorConfig(stale_after_s=10, archive_after_s=20)
        )
        c1.mark_used("skill.x")
        c1.mark_used("skill.x")
        c1.pin("skill.x")

        # New curator, same backing file.
        store2 = JSONFileUsageStore(path)
        c2 = Curator(store=store2, clock=clk)
        usage = c2.get("skill.x")
        assert usage is not None
        assert usage.use_count == 2
        assert usage.pinned is True

    def test_set_state_invalid_value_rejected(self):
        c = Curator()
        with pytest.raises(ValueError):
            c.set_state("a", "deleted")  # type: ignore[arg-type]
