"""Result-based graders for workflow SQL eval cases."""

from __future__ import annotations

import json
import math
from typing import Any


def schema_match(expected_columns: list[str], actual_columns: list[str]) -> tuple[bool, str]:
    exp = [str(value) for value in expected_columns]
    act = [str(value) for value in actual_columns]
    if exp == act:
        return True, "schema match"
    return False, f"schema mismatch expected={exp} actual={act}"


def rowset_match(
    expected_rows: list[dict[str, Any]],
    actual_rows: list[dict[str, Any]],
    *,
    numeric_tolerance: float = 0.0,
) -> tuple[bool, str]:
    if len(expected_rows) != len(actual_rows):
        return False, f"rowcount mismatch expected={len(expected_rows)} actual={len(actual_rows)}"

    expected_sorted = sorted((_normalize_row(row) for row in expected_rows), key=_row_sort_key)
    actual_sorted = sorted((_normalize_row(row) for row in actual_rows), key=_row_sort_key)

    for idx, (expected, actual) in enumerate(zip(expected_sorted, actual_sorted)):
        ok, detail = _row_equal(expected, actual, numeric_tolerance=numeric_tolerance)
        if not ok:
            return False, f"row mismatch at index {idx}: {detail}"
    return True, "rowset match"


def evaluate_assertions(
    rows: list[dict[str, Any]],
    assertions: list[str],
    *,
    columns: list[str] | None = None,
) -> tuple[bool, list[str]]:
    failures: list[str] = []
    for assertion in assertions:
        rule = str(assertion).strip()
        if not rule:
            continue

        if rule == "rowcount>0":
            if len(rows) <= 0:
                failures.append("rowcount>0")
            continue

        if rule.startswith("rowcount>="):
            try:
                minimum = int(rule.split("=", 1)[1])
            except ValueError:
                failures.append(f"invalid assertion: {rule}")
                continue
            if len(rows) < minimum:
                failures.append(rule)
            continue

        if rule.startswith("schema_contains:"):
            required = [part.strip() for part in rule.split(":", 1)[1].split(",") if part.strip()]
            # Prefer explicit columns list (works for empty result sets); fall back to row keys
            if columns is not None:
                actual = set(columns)
            elif rows:
                actual = set(rows[0].keys())
            else:
                actual = set()
            missing = [column for column in required if column not in actual]
            if missing:
                failures.append(f"schema_contains missing={missing}")
            continue

        failures.append(f"unsupported assertion: {rule}")

    return not failures, failures


def _normalize_row(row: dict[str, Any]) -> dict[str, Any]:
    normalized: dict[str, Any] = {}
    for key, value in row.items():
        normalized[str(key)] = value
    return normalized


def _row_sort_key(row: dict[str, Any]) -> str:
    return json.dumps(row, sort_keys=True, ensure_ascii=True, default=str)


def _row_equal(
    expected: dict[str, Any],
    actual: dict[str, Any],
    *,
    numeric_tolerance: float,
) -> tuple[bool, str]:
    if set(expected.keys()) != set(actual.keys()):
        return (
            False,
            f"column set differs expected={sorted(expected.keys())} actual={sorted(actual.keys())}",
        )

    for key in sorted(expected.keys()):
        left = expected[key]
        right = actual[key]
        if isinstance(left, (int, float)) and isinstance(right, (int, float)):
            if not _close_enough(float(left), float(right), numeric_tolerance):
                return (
                    False,
                    f"{key} differs expected={left} actual={right} tol={numeric_tolerance}",
                )
            continue
        if left != right:
            return False, f"{key} differs expected={left!r} actual={right!r}"
    return True, ""


def _close_enough(left: float, right: float, tolerance: float) -> bool:
    if tolerance <= 0:
        return left == right
    if left == right:
        return True
    scale = max(1.0, abs(left), abs(right))
    return math.fabs(left - right) <= tolerance * scale


__all__ = ["evaluate_assertions", "rowset_match", "schema_match"]
