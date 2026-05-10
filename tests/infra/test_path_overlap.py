"""Tests for path overlap detection in parallel execution."""

from __future__ import annotations


from brain.agent.agentic import (
    _extract_file_paths,
    _paths_overlap,
    _split_wave_by_path_overlap,
)
from brain.tasks.model import PlanStep


def _step(step_id: str, **args) -> PlanStep:
    return PlanStep(step_id=step_id, description=f"step {step_id}", args=args)


# ---------------------------------------------------------------------------
# _extract_file_paths
# ---------------------------------------------------------------------------


class TestExtractFilePaths:
    def test_extracts_path_key(self):
        step = _step("s1", path="/tmp/file.txt")
        assert _extract_file_paths(step) == ["/tmp/file.txt"]

    def test_extracts_file_path_key(self):
        step = _step("s1", file_path="/tmp/data.csv")
        assert _extract_file_paths(step) == ["/tmp/data.csv"]

    def test_extracts_multiple_keys(self):
        step = _step("s1", src="/tmp/a.txt", dest="/tmp/b.txt")
        paths = _extract_file_paths(step)
        assert "/tmp/a.txt" in paths
        assert "/tmp/b.txt" in paths

    def test_no_path_keys(self):
        step = _step("s1", query="SELECT 1")
        assert _extract_file_paths(step) == []

    def test_ignores_non_string(self):
        step = _step("s1", path=123)
        assert _extract_file_paths(step) == []

    def test_ignores_empty_string(self):
        step = _step("s1", path="")
        assert _extract_file_paths(step) == []


# ---------------------------------------------------------------------------
# _paths_overlap
# ---------------------------------------------------------------------------


class TestPathsOverlap:
    def test_same_path(self):
        assert _paths_overlap("/tmp/file.txt", "/tmp/file.txt")

    def test_parent_child(self):
        assert _paths_overlap("/tmp", "/tmp/file.txt")

    def test_child_parent(self):
        assert _paths_overlap("/tmp/data/file.txt", "/tmp/data")

    def test_no_overlap(self):
        assert not _paths_overlap("/tmp/a.txt", "/tmp/b.txt")

    def test_sibling_dirs(self):
        assert not _paths_overlap("/tmp/dir1/file.txt", "/tmp/dir2/file.txt")

    def test_deep_nesting(self):
        assert _paths_overlap("/a/b/c/d", "/a/b/c/d/e/f")


# ---------------------------------------------------------------------------
# _split_wave_by_path_overlap
# ---------------------------------------------------------------------------


class TestSplitWave:
    def test_single_step(self):
        steps = [_step("s1", path="/tmp/a.txt")]
        waves = _split_wave_by_path_overlap(steps)
        assert len(waves) == 1
        assert len(waves[0]) == 1

    def test_no_overlap_same_wave(self):
        steps = [
            _step("s1", path="/tmp/a.txt"),
            _step("s2", path="/tmp/b.txt"),
        ]
        waves = _split_wave_by_path_overlap(steps)
        assert len(waves) == 1
        assert len(waves[0]) == 2

    def test_overlap_split_into_sub_waves(self):
        steps = [
            _step("s1", path="/tmp/data"),
            _step("s2", path="/tmp/data/file.txt"),
        ]
        waves = _split_wave_by_path_overlap(steps)
        assert len(waves) == 2
        assert len(waves[0]) == 1
        assert len(waves[1]) == 1

    def test_same_path_split(self):
        steps = [
            _step("s1", path="/tmp/output.txt"),
            _step("s2", path="/tmp/output.txt"),
        ]
        waves = _split_wave_by_path_overlap(steps)
        assert len(waves) == 2

    def test_mixed_overlap_and_independent(self):
        steps = [
            _step("s1", path="/tmp/a.txt"),
            _step("s2", path="/tmp/a.txt"),  # conflicts with s1
            _step("s3", path="/tmp/b.txt"),  # independent
        ]
        waves = _split_wave_by_path_overlap(steps)
        # s1 and s3 can be in same sub-wave, s2 must be separate
        all_ids = [[s.step_id for s in w] for w in waves]
        # s1 and s2 must be in different sub-waves
        for w in all_ids:
            assert not ("s1" in w and "s2" in w)

    def test_no_paths_all_parallel(self):
        steps = [
            _step("s1", query="SELECT 1"),
            _step("s2", query="SELECT 2"),
        ]
        waves = _split_wave_by_path_overlap(steps)
        # Steps with no paths go to first sub-wave
        total = sum(len(w) for w in waves)
        assert total == 2

    def test_empty_wave(self):
        waves = _split_wave_by_path_overlap([])
        assert waves == [[]]
