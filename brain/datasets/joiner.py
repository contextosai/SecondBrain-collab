"""Join coverage analysis — match rate, orphan rows, cardinality, caveats."""

from __future__ import annotations

from pathlib import Path

from brain.datasets.loader import load_dataset
from brain.datasets.models import JoinReport

_NULL_SENTINELS = {None, "", "null", "none", "na", "n/a", "nan"}


def check_join(
    left_path: str | Path,
    right_path: str | Path,
    key: str,
) -> JoinReport:
    """Analyse join quality between two dataset files on a common key.

    Reports match rate, orphan counts, cardinality, and explicit caveats so
    you can decide whether the join is safe before merging.

    Args:
        left_path: Path to the left dataset file.
        right_path: Path to the right dataset file.
        key: Column name used as the join key.

    Returns:
        JoinReport with coverage stats and actionable caveats.
    """
    left_rows, _ = load_dataset(left_path)
    right_rows, _ = load_dataset(right_path)

    caveats: list[str] = []

    # Validate key presence
    left_headers = set(left_rows[0].keys()) if left_rows else set()
    right_headers = set(right_rows[0].keys()) if right_rows else set()
    if key not in left_headers:
        caveats.append(f"Key '{key}' not found in left dataset — available: {sorted(left_headers)}")
    if key not in right_headers:
        caveats.append(
            f"Key '{key}' not found in right dataset — available: {sorted(right_headers)}"
        )

    if key not in left_headers or key not in right_headers:
        return JoinReport(
            left_path=str(left_path),
            right_path=str(right_path),
            join_key=key,
            left_rows=len(left_rows),
            right_rows=len(right_rows),
            matched_rows=0,
            left_orphans=0,
            right_orphans=0,
            match_rate_left=0.0,
            match_rate_right=0.0,
            cardinality="unknown",
            caveats=caveats,
        )

    # Build key sets (normalise to string, skip nulls)
    left_key_vals = [_norm(row.get(key)) for row in left_rows]
    right_key_vals = [_norm(row.get(key)) for row in right_rows]

    left_valid = [v for v in left_key_vals if v is not None]
    right_valid = [v for v in right_key_vals if v is not None]

    left_key_set = set(left_valid)
    right_key_set = set(right_valid)
    matched = left_key_set & right_key_set

    left_orphan_keys = left_key_set - right_key_set
    right_orphan_keys = right_key_set - left_key_set

    # Row-level match counts (keys can repeat in non-1:1 joins)
    left_matched_rows = sum(1 for v in left_key_vals if v in matched)
    right_matched_rows = sum(1 for v in right_key_vals if v in matched)

    match_rate_left = left_matched_rows / len(left_rows) if left_rows else 0.0
    match_rate_right = right_matched_rows / len(right_rows) if right_rows else 0.0

    # Cardinality
    left_counts: dict[str, int] = {}
    for v in left_valid:
        left_counts[v] = left_counts.get(v, 0) + 1
    right_counts: dict[str, int] = {}
    for v in right_valid:
        right_counts[v] = right_counts.get(v, 0) + 1

    left_unique = all(c == 1 for c in left_counts.values())
    right_unique = all(c == 1 for c in right_counts.values())

    if left_unique and right_unique:
        cardinality = "1:1"
    elif left_unique:
        cardinality = "1:N"
    elif right_unique:
        cardinality = "M:1"
    else:
        cardinality = "M:N"

    # Caveats
    null_left = len(left_key_vals) - len(left_valid)
    null_right = len(right_key_vals) - len(right_valid)
    if null_left:
        caveats.append(
            f"{null_left} left rows have null/missing key '{key}' and will be dropped in an INNER JOIN."  # noqa: E501
        )
    if null_right:
        caveats.append(
            f"{null_right} right rows have null/missing key '{key}' and will be dropped in an INNER JOIN."  # noqa: E501
        )
    if match_rate_left < 0.8 and len(left_rows) > 0:
        caveats.append(
            f"Low left-side match rate ({match_rate_left:.1%}) — "
            f"{len(left_orphan_keys)} left key(s) have no match in right dataset."
        )
    if match_rate_right < 0.8 and len(right_rows) > 0:
        caveats.append(
            f"Low right-side match rate ({match_rate_right:.1%}) — "
            f"{len(right_orphan_keys)} right key(s) have no match in left dataset."
        )
    if cardinality == "M:N":
        caveats.append(
            "M:N cardinality detected — the join will produce more rows than either input. "
            "Verify this is intentional before merging."
        )

    return JoinReport(
        left_path=str(left_path),
        right_path=str(right_path),
        join_key=key,
        left_rows=len(left_rows),
        right_rows=len(right_rows),
        matched_rows=len(matched),
        left_orphans=len(left_orphan_keys),
        right_orphans=len(right_orphan_keys),
        match_rate_left=match_rate_left,
        match_rate_right=match_rate_right,
        cardinality=cardinality,
        caveats=caveats,
    )


def _norm(val: object) -> str | None:
    """Normalise a value to a string key, returning None for nulls."""
    if val is None:
        return None
    s = str(val).strip()
    if s.lower() in _NULL_SENTINELS or s == "":
        return None
    return s
