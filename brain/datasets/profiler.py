"""Dataset profiler — per-column statistics, null rates, candidate keys, caveats."""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any

from brain.datasets.loader import load_dataset
from brain.datasets.models import ColumnProfile, DataProfile

# Null-like sentinel values treated as missing
_NULL_SENTINELS = {None, "", "null", "none", "na", "n/a", "nan", "#n/a", "#na"}


def profile_dataset(path: str | Path) -> DataProfile:
    """Profile a dataset file and return a DataProfile with per-column stats.

    Args:
        path: Path to a CSV, TSV, Excel, JSON, or JSONL file.

    Returns:
        DataProfile with shape info, per-column statistics, candidate keys, and caveats.
    """
    p = Path(path)
    rows, fmt = load_dataset(p)
    file_size = p.stat().st_size if p.exists() else 0
    profiled_at = (
        datetime.datetime.now(datetime.timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )

    if not rows:
        return DataProfile(
            path=str(p),
            format=fmt,
            rows=0,
            cols=0,
            file_size_bytes=file_size,
            columns=[],
            candidate_keys=[],
            caveats=["Dataset is empty — no rows found."],
            profiled_at=profiled_at,
        )

    headers = list(rows[0].keys())
    total = len(rows)
    col_profiles: list[ColumnProfile] = []
    candidate_keys: list[str] = []

    for col in headers:
        raw_values = [row.get(col) for row in rows]
        non_null = [
            v for v in raw_values if str(v).strip().lower() not in _NULL_SENTINELS and v is not None
        ]
        null_count = total - len(non_null)
        null_rate = null_count / total if total else 0.0

        str_values = [str(v).strip() for v in non_null]
        unique_vals = set(str_values)
        unique_count = len(unique_vals)
        unique_rate = unique_count / total if total else 0.0

        is_candidate_key = (unique_count == total) and (null_count == 0)

        dtype = _infer_dtype(str_values[:100])  # sample for performance

        # Sample values — up to 3 unique
        sample = list(dict.fromkeys(str_values))[:3]

        # Min / max for numeric types
        min_val: Any = None
        max_val: Any = None
        if dtype in ("int", "float") and str_values:
            try:
                nums = [float(v) for v in str_values]
                min_val = int(min(nums)) if dtype == "int" else round(min(nums), 6)
                max_val = int(max(nums)) if dtype == "int" else round(max(nums), 6)
            except (ValueError, TypeError):
                pass

        cp = ColumnProfile(
            name=col,
            dtype=dtype,
            null_count=null_count,
            null_rate=null_rate,
            unique_count=unique_count,
            unique_rate=unique_rate,
            is_candidate_key=is_candidate_key,
            sample_values=sample,
            min_val=min_val,
            max_val=max_val,
        )
        col_profiles.append(cp)
        if is_candidate_key:
            candidate_keys.append(col)

    caveats = _build_caveats(col_profiles, total, candidate_keys)

    return DataProfile(
        path=str(p),
        format=fmt,
        rows=total,
        cols=len(headers),
        file_size_bytes=file_size,
        columns=col_profiles,
        candidate_keys=candidate_keys,
        caveats=caveats,
        profiled_at=profiled_at,
    )


def _infer_dtype(str_values: list[str]) -> str:
    """Infer the most specific dtype from a sample of string values."""
    if not str_values:
        return "str"
    sample = str_values[:50]
    int_ok = True
    float_ok = True
    bool_ok = True
    for v in sample:
        lower = v.strip().lower()
        if lower not in ("true", "false", "1", "0", "yes", "no"):
            bool_ok = False
        try:
            int(v.strip())
        except (ValueError, TypeError):
            int_ok = False
        try:
            float(v.strip())
        except (ValueError, TypeError):
            float_ok = False
    if int_ok:
        return "int"
    if float_ok:
        return "float"
    if bool_ok:
        return "bool"
    return "str"


def _build_caveats(
    cols: list[ColumnProfile],
    total_rows: int,
    candidate_keys: list[str],
) -> list[str]:
    caveats: list[str] = []

    high_null = [c.name for c in cols if c.null_rate > 0.5]
    if high_null:
        caveats.append(
            f"High null rate (>50%) in column(s): {', '.join(high_null)}. "
            "Statistical conclusions about these columns may be unreliable."
        )

    if not candidate_keys:
        caveats.append(
            "No candidate key detected — rows may not be uniquely identifiable. "
            "Consider adding a surrogate ID before joining."
        )

    if total_rows < 10:
        caveats.append(
            f"Small dataset ({total_rows} rows) — results may not be statistically representative."
        )

    all_str = [c.name for c in cols if c.dtype == "str" and c.unique_count == total_rows]
    all_str_non_key = [c for c in all_str if c not in candidate_keys]
    if all_str_non_key and total_rows >= 10:
        caveats.append(
            f"Column(s) {all_str_non_key} have all-unique string values but contain nulls — "
            "potential candidate keys with data quality issues."
        )

    return caveats
