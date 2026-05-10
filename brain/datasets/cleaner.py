"""Dataset cleaner — deduplication, null-fill, whitespace normalisation."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from brain.datasets.loader import load_dataset
from brain.datasets.models import CleanReport

_NULL_SENTINELS = {None, "", "null", "none", "na", "n/a", "nan"}


def clean_dataset(
    input_path: str | Path,
    output_path: str | Path,
    *,
    dedup: bool = True,
    fill_null: str | None = None,
    strip_whitespace: bool = True,
) -> CleanReport:
    """Clean a dataset file and write the result to output_path (CSV).

    Operations applied in order:
      1. strip_whitespace — strip leading/trailing whitespace from string cells
      2. fill_null — replace null/empty cells with a sentinel string
      3. dedup — remove exact-duplicate rows

    Args:
        input_path: Source file (CSV, TSV, Excel, JSON, JSONL).
        output_path: Destination CSV path.
        dedup: Remove duplicate rows (default True).
        fill_null: Replace empty/null cells with this string (default: leave as-is).
        strip_whitespace: Strip cell whitespace (default True).

    Returns:
        CleanReport summarising what changed.
    """
    inp = Path(input_path)
    out = Path(output_path)

    rows, _ = load_dataset(inp)
    rows_before = len(rows)
    ops: list[str] = []
    duplicates_removed = 0
    nulls_filled = 0

    if strip_whitespace:
        rows = [_strip_row(row) for row in rows]
        ops.append("strip_whitespace")

    if fill_null is not None:
        rows, nulls_filled = _fill_null_cells(rows, fill_null)
        ops.append(f"fill_null='{fill_null}' ({nulls_filled} cells filled)")

    if dedup:
        rows, duplicates_removed = _dedup_rows(rows)
        ops.append(f"dedup ({duplicates_removed} duplicates removed)")

    # Write output
    out.parent.mkdir(parents=True, exist_ok=True)
    headers: list[str] = list(rows[0].keys()) if rows else []
    with open(out, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)

    return CleanReport(
        input_path=str(inp),
        output_path=str(out),
        rows_before=rows_before,
        rows_after=len(rows),
        duplicates_removed=duplicates_removed,
        nulls_filled=nulls_filled,
        ops_applied=ops,
    )


def _strip_row(row: dict[str, Any]) -> dict[str, Any]:
    return {k: (v.strip() if isinstance(v, str) else v) for k, v in row.items()}


def _fill_null_cells(
    rows: list[dict[str, Any]],
    fill: str,
) -> tuple[list[dict[str, Any]], int]:
    filled = 0
    result = []
    for row in rows:
        new_row: dict[str, Any] = {}
        for k, v in row.items():
            if v is None or (isinstance(v, str) and v.strip().lower() in _NULL_SENTINELS):
                new_row[k] = fill
                filled += 1
            else:
                new_row[k] = v
        result.append(new_row)
    return result, filled


def _dedup_rows(
    rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    seen: set[tuple[tuple[str, str], ...]] = set()
    deduped: list[dict[str, Any]] = []
    for row in rows:
        key = tuple(sorted((str(k), str(v) if v is not None else "") for k, v in row.items()))
        if key not in seen:
            seen.add(key)
            deduped.append(row)
    return deduped, len(rows) - len(deduped)
