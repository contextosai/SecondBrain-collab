"""Tests for sb autodata diversity — dataset-level analysis."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain.autodata.diversity import (
    DiversityReport,
    analyze_run,
    detect_near_duplicates,
    iter_accepted_items,
    jaccard,
)

pytestmark = [pytest.mark.integration]


# ──────────────────────────────────────────────────────────────────────────────
# Helpers


def _write_accepted(run_dir: Path, items: list[dict]) -> Path:
    run_dir.mkdir(parents=True, exist_ok=True)
    path = run_dir / "accepted.jsonl"
    with path.open("w", encoding="utf-8") as f:
        for item in items:
            f.write(json.dumps(item) + "\n")
    return path


def _item(
    *,
    source_id: str,
    question: str,
    qtype: str = "reasoning",
    skills: list[str] | None = None,
    rubric: list[dict] | None = None,
) -> dict:
    return {
        "source_id": source_id,
        "source_title": source_id,
        "question": question,
        "context": "ctx",
        "reference_answer": "ref",
        "rubric": rubric or [{"name": "correctness", "weight": 5}],
        "question_type": qtype,
        "reasoning_skills": skills or [],
        "rounds_to_accept": 1,
    }


# ──────────────────────────────────────────────────────────────────────────────
# Jaccard + near-duplicate detection


def test_jaccard_identical():
    assert jaccard({"a", "b"}, {"a", "b"}) == 1.0


def test_jaccard_disjoint():
    assert jaccard({"a"}, {"b"}) == 0.0


def test_jaccard_partial():
    assert jaccard({"a", "b", "c"}, {"b", "c", "d"}) == pytest.approx(2 / 4)


def test_jaccard_empty_inputs():
    assert jaccard(set(), set()) == 0.0


def test_detect_near_duplicates_groups_similar_questions():
    questions = [
        "Why does the algorithm converge in O(log n)?",
        "Why does the algorithm converge in O(log n) exactly?",  # near-dupe of #0
        "How does pivot imbalance affect quicksort?",
        "What is the runtime of mergesort?",
    ]
    groups = detect_near_duplicates(questions, threshold=0.7)
    assert len(groups) == 1
    g = groups[0]
    assert g.representative_idx == 0
    assert set(g.member_indices) == {0, 1}
    assert g.max_similarity > 0.7


def test_detect_near_duplicates_no_clusters_below_threshold():
    questions = [
        "Why does mergesort run in O(n log n)?",
        "How does BFS traverse a graph?",
        "What makes Bloom filters memory-efficient?",
    ]
    groups = detect_near_duplicates(questions, threshold=0.5)
    assert groups == []


def test_detect_near_duplicates_threshold_validation():
    with pytest.raises(ValueError):
        detect_near_duplicates(["a"], threshold=0.0)
    with pytest.raises(ValueError):
        detect_near_duplicates(["a"], threshold=1.5)


# ──────────────────────────────────────────────────────────────────────────────
# iter_accepted_items


def test_iter_accepted_items_skips_malformed_lines(tmp_path: Path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "accepted.jsonl").write_text(
        '{"source_id": "ok"}\nthis is not json\n{"source_id": "ok2"}\n',
        encoding="utf-8",
    )
    items = list(iter_accepted_items(run_dir))
    assert [it["source_id"] for it in items] == ["ok", "ok2"]


def test_iter_accepted_items_returns_empty_for_missing_file(tmp_path: Path):
    items = list(iter_accepted_items(tmp_path / "no-such-run"))
    assert items == []


# ──────────────────────────────────────────────────────────────────────────────
# analyze_run


def test_analyze_run_empty_directory(tmp_path: Path):
    report = analyze_run(tmp_path / "empty")
    assert isinstance(report, DiversityReport)
    assert report.total_items == 0
    assert report.distinct_sources == 0
    assert report.effective_size == 0


def test_analyze_run_full_report(tmp_path: Path):
    run_dir = tmp_path / "run"
    items = [
        _item(
            source_id="paper-1",
            question="Why log n bound on this recurrence?",
            qtype="reasoning",
            skills=["recurrence", "bound"],
            rubric=[{"name": "correctness", "weight": 5}, {"name": "reasoning", "weight": 3}],
        ),
        _item(
            source_id="paper-2",
            question="How does merging cost split per level?",
            qtype="reasoning",
            skills=["divide-conquer"],
            rubric=[{"name": "level_work", "weight": 5}],
        ),
        # Near-dupe of #0
        _item(
            source_id="paper-3",
            question="Why log n bound on this exact recurrence?",
            qtype="reasoning",
            skills=["recurrence"],
        ),
        # Different question type
        _item(
            source_id="paper-4",
            question="What is amortized cost of doubling?",
            qtype="application",
            skills=["amortized"],
        ),
    ]
    _write_accepted(run_dir, items)

    report = analyze_run(run_dir, near_duplicate_threshold=0.7)
    assert report.total_items == 4
    assert report.distinct_sources == 4
    assert report.source_coverage == 1.0
    assert report.question_type_counts == {"reasoning": 3, "application": 1}
    assert report.reasoning_skill_counts["recurrence"] == 2
    assert report.reasoning_skill_counts["divide-conquer"] == 1
    # correctness comes from item #0 explicit rubric + #2 and #3 default rubric
    assert report.rubric_criterion_counts["correctness"] == 3
    assert report.rubric_criterion_counts["reasoning"] == 1
    assert report.rubric_criterion_counts["level_work"] == 1
    assert len(report.near_duplicate_groups) == 1
    assert report.effective_size == 3  # one near-dupe collapsed


def test_analyze_run_handles_repeated_source_ids(tmp_path: Path):
    run_dir = tmp_path / "run"
    items = [
        _item(source_id="paper-1", question="Q1"),
        _item(source_id="paper-1", question="Q2"),  # same source, different Q
        _item(source_id="paper-2", question="Q3"),
    ]
    _write_accepted(run_dir, items)
    report = analyze_run(run_dir)
    assert report.total_items == 3
    assert report.distinct_sources == 2
    assert report.source_coverage == pytest.approx(2 / 3)


def test_analyze_run_to_dict_is_json_serializable(tmp_path: Path):
    run_dir = tmp_path / "run"
    _write_accepted(run_dir, [_item(source_id="p1", question="Q1")])
    report = analyze_run(run_dir)
    payload = report.to_dict()
    serialized = json.dumps(payload)
    parsed = json.loads(serialized)
    assert parsed["total_items"] == 1


# ──────────────────────────────────────────────────────────────────────────────
# CLI


def test_cli_diversity_runs_and_prints_summary(tmp_path: Path):
    from typer.testing import CliRunner

    from brain.cli import app

    run_dir = tmp_path / "run-cli"
    _write_accepted(
        run_dir,
        [
            _item(source_id="p1", question="Why does this hold?", qtype="reasoning"),
            _item(source_id="p2", question="What about this?", qtype="factual"),
        ],
    )

    runner = CliRunner()
    result = runner.invoke(app, ["autodata", "diversity", str(run_dir)])
    assert result.exit_code == 0, result.output
    assert "total_items:" in result.output
    assert "distinct_sources:" in result.output


def test_cli_diversity_json_emits_parseable_payload(tmp_path: Path):
    from typer.testing import CliRunner

    from brain.cli import app

    run_dir = tmp_path / "run-json"
    _write_accepted(run_dir, [_item(source_id="p1", question="Q")])

    runner = CliRunner()
    result = runner.invoke(app, ["autodata", "diversity", str(run_dir), "--json"])
    assert result.exit_code == 0, result.output
    parsed = json.loads(result.output)
    assert parsed["total_items"] == 1


def test_cli_diversity_missing_run_dir_errors(tmp_path: Path):
    from typer.testing import CliRunner

    from brain.cli import app

    runner = CliRunner()
    result = runner.invoke(app, ["autodata", "diversity", str(tmp_path / "missing")])
    assert result.exit_code == 1
