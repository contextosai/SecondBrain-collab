"""Export AutoData accepted items into ``brain/datasets/`` formats.

AutoData's accepted items live as JSONL under ``state/autodata/<run_id>/accepted.jsonl``
with a moderately-nested shape (rubric is a list of dicts, reasoning_skills is a list
of strings). For downstream profiling / cleaning / SQL ingest via ``brain.datasets``,
that nested shape needs to be flattened to a row-oriented schema.

This module provides:

  • ``flatten_item()`` — one accepted item → one flat row dict
  • ``export_run()`` — full run dir → CSV / JSONL / JSON
  • Optional dedup pass via :func:`brain.autodata.diversity.detect_near_duplicates`

Output format support is delegated to ``brain.datasets.loader`` (CSV/JSONL/JSON/Excel)
so the same ``sb codebase profile`` etc. commands work on AutoData exports.
"""

from __future__ import annotations

import csv
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from .diversity import iter_accepted_items, detect_near_duplicates

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────────────
# Flatten


# Stable column order — used by the CSV writer header and tests.
DATASET_COLUMNS: tuple[str, ...] = (
    "source_id",
    "source_title",
    "question",
    "context",
    "reference_answer",
    "question_type",
    "reasoning_skills",
    "rubric_json",
    "rubric_weight_total",
    "rounds_to_accept",
)


def flatten_item(item: dict[str, Any]) -> dict[str, Any]:
    """Project one accepted item into a flat row dict.

    Lists become semicolon-separated strings; dicts become JSON. Missing
    optional fields default to empty string / 0 to keep the schema dense.
    """

    rubric = item.get("rubric") or []
    if not isinstance(rubric, list):
        rubric = []
    skills = item.get("reasoning_skills") or []
    if not isinstance(skills, list):
        skills = []

    weight_total = 0
    for c in rubric:
        if isinstance(c, dict):
            try:
                weight_total += int(c.get("weight", 0))
            except (TypeError, ValueError):
                pass

    return {
        "source_id": str(item.get("source_id") or ""),
        "source_title": str(item.get("source_title") or ""),
        "question": str(item.get("question") or ""),
        "context": str(item.get("context") or ""),
        "reference_answer": str(item.get("reference_answer") or ""),
        "question_type": str(item.get("question_type") or "unknown"),
        "reasoning_skills": ";".join(str(s).strip() for s in skills if str(s).strip()),
        "rubric_json": json.dumps(rubric, ensure_ascii=False),
        "rubric_weight_total": weight_total,
        "rounds_to_accept": int(item.get("rounds_to_accept") or 0),
    }


# ──────────────────────────────────────────────────────────────────────────────
# Export


@dataclass
class ExportReport:
    """Summary of an export pass."""

    output_path: Path
    format: Literal["csv", "jsonl", "json"]
    rows_input: int
    rows_output: int
    duplicates_dropped: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "output_path": str(self.output_path),
            "format": self.format,
            "rows_input": self.rows_input,
            "rows_output": self.rows_output,
            "duplicates_dropped": self.duplicates_dropped,
        }


_FORMATS: dict[str, str] = {
    ".csv": "csv",
    ".jsonl": "jsonl",
    ".ndjson": "jsonl",
    ".json": "json",
}


def _resolve_format(path: Path, explicit: str | None) -> Literal["csv", "jsonl", "json"]:
    if explicit:
        if explicit not in {"csv", "jsonl", "json"}:
            raise ValueError(f"unsupported format: {explicit}")
        return explicit  # type: ignore[return-value]
    inferred = _FORMATS.get(path.suffix.lower())
    if inferred is None:
        raise ValueError(
            f"cannot infer format from suffix {path.suffix!r}; pass format= explicitly"
        )
    return inferred  # type: ignore[return-value]


def export_run(
    run_dir: Path,
    *,
    output: Path,
    format: str | None = None,
    dedup: bool = False,
    dedup_threshold: float = 0.85,
) -> ExportReport:
    """Read ``run_dir/accepted.jsonl``, flatten, optionally dedup, write.

    Returns an :class:`ExportReport` with row counts pre/post dedup.
    """

    fmt = _resolve_format(output, format)
    items = list(iter_accepted_items(run_dir))
    rows_input = len(items)

    if dedup and items:
        questions = [str(item.get("question") or "") for item in items]
        groups = detect_near_duplicates(questions, threshold=dedup_threshold)
        keep_indices = set(range(len(items)))
        for g in groups:
            for idx in g.member_indices[1:]:  # keep representative, drop others
                keep_indices.discard(idx)
        items = [items[i] for i in sorted(keep_indices)]

    rows_output = len(items)
    duplicates_dropped = rows_input - rows_output

    output.parent.mkdir(parents=True, exist_ok=True)
    flat_rows = [flatten_item(item) for item in items]

    if fmt == "csv":
        with output.open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(DATASET_COLUMNS))
            writer.writeheader()
            for row in flat_rows:
                writer.writerow(row)
    elif fmt == "jsonl":
        with output.open("w", encoding="utf-8") as f:
            for row in flat_rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
    elif fmt == "json":
        output.write_text(
            json.dumps(flat_rows, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    return ExportReport(
        output_path=output,
        format=fmt,
        rows_input=rows_input,
        rows_output=rows_output,
        duplicates_dropped=duplicates_dropped,
    )


# ──────────────────────────────────────────────────────────────────────────────
# Profile via brain.datasets.profiler


def profile_run(
    run_dir: Path,
    *,
    dedup: bool = False,
    dedup_threshold: float = 0.85,
) -> tuple[ExportReport, "object"]:
    """Export to a temp JSONL and profile via ``brain.datasets.profile_dataset``.

    Returns ``(export_report, data_profile)``. The intermediate JSONL is
    cleaned up by the caller — we hand back the path inside the report.
    """

    from tempfile import NamedTemporaryFile

    from brain.datasets import profile_dataset

    with NamedTemporaryFile(
        suffix=".jsonl", delete=False, mode="w", encoding="utf-8"
    ) as tmp:
        tmp_path = Path(tmp.name)
    report = export_run(
        run_dir, output=tmp_path, format="jsonl",
        dedup=dedup, dedup_threshold=dedup_threshold,
    )
    profile = profile_dataset(tmp_path)
    return report, profile


__all__ = [
    "DATASET_COLUMNS",
    "ExportReport",
    "export_run",
    "flatten_item",
    "profile_run",
]
