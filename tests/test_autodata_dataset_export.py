"""Tests for sb autodata to-dataset / profile — brain.datasets integration."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from brain.autodata.dataset_export import (
    DATASET_COLUMNS,
    ExportReport,
    export_run,
    flatten_item,
    profile_run,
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


def _accepted_item(
    *,
    source_id: str = "p1",
    question: str = "Why does this hold?",
    skills: list[str] | None = None,
    rubric: list[dict] | None = None,
    rounds_to_accept: int = 1,
) -> dict:
    return {
        "source_id": source_id,
        "source_title": source_id.title(),
        "question": question,
        "context": "ctx body",
        "reference_answer": "ref body",
        "rubric": rubric
        or [
            {"name": "correctness", "weight": 5, "description": "x"},
            {"name": "reasoning", "weight": 3, "description": "y"},
        ],
        "question_type": "reasoning",
        "reasoning_skills": skills or ["recurrence", "log-bound"],
        "rounds_to_accept": rounds_to_accept,
    }


# ──────────────────────────────────────────────────────────────────────────────
# flatten_item


def test_flatten_item_produces_expected_keys():
    flat = flatten_item(_accepted_item())
    assert set(flat.keys()) == set(DATASET_COLUMNS)
    assert flat["source_id"] == "p1"
    assert flat["question"] == "Why does this hold?"
    assert flat["question_type"] == "reasoning"
    assert flat["reasoning_skills"] == "recurrence;log-bound"
    assert flat["rubric_weight_total"] == 8
    assert flat["rounds_to_accept"] == 1
    # Rubric is round-trippable JSON
    parsed = json.loads(flat["rubric_json"])
    assert isinstance(parsed, list) and len(parsed) == 2


def test_flatten_item_handles_missing_optional_fields():
    flat = flatten_item({"source_id": "p1", "question": "Q?"})
    assert flat["context"] == ""
    assert flat["question_type"] == "unknown"
    assert flat["reasoning_skills"] == ""
    assert flat["rubric_weight_total"] == 0
    assert flat["rounds_to_accept"] == 0


def test_flatten_item_tolerates_malformed_rubric():
    flat = flatten_item({"source_id": "p1", "question": "Q", "rubric": "not a list"})
    assert flat["rubric_weight_total"] == 0
    assert json.loads(flat["rubric_json"]) == []


# ──────────────────────────────────────────────────────────────────────────────
# export_run — formats


def test_export_run_csv(tmp_path: Path):
    run_dir = tmp_path / "run"
    _write_accepted(run_dir, [_accepted_item(source_id="p1"), _accepted_item(source_id="p2")])

    out = tmp_path / "dataset.csv"
    report = export_run(run_dir, output=out)
    assert isinstance(report, ExportReport)
    assert report.format == "csv"
    assert report.rows_input == 2
    assert report.rows_output == 2
    assert report.duplicates_dropped == 0

    rows = list(csv.DictReader(out.open(encoding="utf-8")))
    assert len(rows) == 2
    assert set(rows[0].keys()) == set(DATASET_COLUMNS)
    assert {r["source_id"] for r in rows} == {"p1", "p2"}


def test_export_run_jsonl(tmp_path: Path):
    run_dir = tmp_path / "run"
    _write_accepted(run_dir, [_accepted_item(source_id="p1")])
    out = tmp_path / "dataset.jsonl"
    report = export_run(run_dir, output=out)
    assert report.format == "jsonl"
    lines = out.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    parsed = json.loads(lines[0])
    assert parsed["source_id"] == "p1"


def test_export_run_json_array(tmp_path: Path):
    run_dir = tmp_path / "run"
    _write_accepted(run_dir, [_accepted_item(), _accepted_item(source_id="p2")])
    out = tmp_path / "dataset.json"
    report = export_run(run_dir, output=out)
    assert report.format == "json"
    parsed = json.loads(out.read_text(encoding="utf-8"))
    assert isinstance(parsed, list) and len(parsed) == 2


def test_export_run_explicit_format_overrides_suffix(tmp_path: Path):
    run_dir = tmp_path / "run"
    _write_accepted(run_dir, [_accepted_item()])
    out = tmp_path / "no_suffix"
    report = export_run(run_dir, output=out, format="jsonl")
    assert report.format == "jsonl"
    assert out.exists()


def test_export_run_unknown_format_errors(tmp_path: Path):
    run_dir = tmp_path / "run"
    _write_accepted(run_dir, [_accepted_item()])
    with pytest.raises(ValueError):
        export_run(run_dir, output=tmp_path / "x.weird", format=None)
    with pytest.raises(ValueError):
        export_run(run_dir, output=tmp_path / "x.csv", format="parquet")


# ──────────────────────────────────────────────────────────────────────────────
# Dedup


def test_export_run_dedup_collapses_near_duplicates(tmp_path: Path):
    run_dir = tmp_path / "run"
    _write_accepted(
        run_dir,
        [
            _accepted_item(source_id="p1", question="Why does the algorithm converge in O(log n)?"),
            _accepted_item(
                source_id="p2", question="Why does the algorithm converge in O(log n) exactly?"
            ),
            _accepted_item(source_id="p3", question="What is the runtime of mergesort?"),
        ],
    )
    out = tmp_path / "dataset.jsonl"
    report = export_run(run_dir, output=out, dedup=True, dedup_threshold=0.7)
    assert report.rows_input == 3
    assert report.rows_output == 2
    assert report.duplicates_dropped == 1


def test_export_run_no_dedup_preserves_all(tmp_path: Path):
    run_dir = tmp_path / "run"
    _write_accepted(
        run_dir,
        [
            _accepted_item(source_id="p1", question="Q"),
            _accepted_item(source_id="p2", question="Q"),
        ],
    )
    out = tmp_path / "dataset.jsonl"
    report = export_run(run_dir, output=out, dedup=False)
    assert report.rows_output == 2


# ──────────────────────────────────────────────────────────────────────────────
# Empty input


def test_export_run_empty_writes_header_only_csv(tmp_path: Path):
    run_dir = tmp_path / "empty"
    run_dir.mkdir()
    out = tmp_path / "dataset.csv"
    report = export_run(run_dir, output=out)
    assert report.rows_output == 0
    rows = list(csv.DictReader(out.open(encoding="utf-8")))
    assert rows == []
    # Header still present
    assert out.read_text(encoding="utf-8").startswith(",".join(DATASET_COLUMNS))


# ──────────────────────────────────────────────────────────────────────────────
# profile_run — integration with brain.datasets.profile_dataset


def test_profile_run_returns_data_profile(tmp_path: Path):
    run_dir = tmp_path / "run"
    _write_accepted(
        run_dir,
        [_accepted_item(source_id="p1"), _accepted_item(source_id="p2")],
    )
    export_report, profile = profile_run(run_dir)
    assert export_report.format == "jsonl"
    assert export_report.rows_output == 2
    assert profile.rows == 2
    column_names = {c.name for c in profile.columns}
    # Stable columns — these MUST appear in every export.
    for col in DATASET_COLUMNS:
        assert col in column_names, f"column {col!r} missing from profile"


# ──────────────────────────────────────────────────────────────────────────────
# CLI


def test_cli_to_dataset_writes_jsonl(tmp_path: Path):
    from typer.testing import CliRunner

    from brain.cli import app

    run_dir = tmp_path / "run"
    _write_accepted(run_dir, [_accepted_item(source_id="p1")])
    out = tmp_path / "dataset.jsonl"

    runner = CliRunner()
    result = runner.invoke(app, ["autodata", "to-dataset", str(run_dir), "--out", str(out)])
    assert result.exit_code == 0, result.output
    assert "Exported 1 rows" in result.output
    assert out.exists()


def test_cli_profile_runs_end_to_end(tmp_path: Path):
    from typer.testing import CliRunner

    from brain.cli import app

    run_dir = tmp_path / "run"
    _write_accepted(run_dir, [_accepted_item(source_id="p1"), _accepted_item(source_id="p2")])
    runner = CliRunner()
    result = runner.invoke(app, ["autodata", "profile", str(run_dir)])
    assert result.exit_code == 0, result.output
    assert "rows: 2" in result.output
    assert "columns:" in result.output


def test_cli_to_dataset_missing_run_dir_errors(tmp_path: Path):
    from typer.testing import CliRunner

    from brain.cli import app

    runner = CliRunner()
    result = runner.invoke(
        app,
        ["autodata", "to-dataset", str(tmp_path / "missing"), "--out", str(tmp_path / "x.jsonl")],
    )
    assert result.exit_code == 1
