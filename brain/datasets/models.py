"""Data models for dataset profiling, join analysis, and cleaning."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ColumnProfile:
    """Per-column statistics from a dataset profile pass."""

    name: str
    dtype: str  # "int", "float", "bool", "str"
    null_count: int
    null_rate: float  # 0.0–1.0
    unique_count: int
    unique_rate: float  # 0.0–1.0
    is_candidate_key: bool
    sample_values: list[Any] = field(default_factory=list)
    min_val: Any = None
    max_val: Any = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "dtype": self.dtype,
            "null_count": self.null_count,
            "null_rate": round(self.null_rate, 4),
            "unique_count": self.unique_count,
            "unique_rate": round(self.unique_rate, 4),
            "is_candidate_key": self.is_candidate_key,
            "sample_values": self.sample_values,
            "min_val": self.min_val,
            "max_val": self.max_val,
        }


@dataclass
class DataProfile:
    """Full profile of a dataset file."""

    path: str
    format: str  # "csv", "tsv", "excel", "json", "jsonl"
    rows: int
    cols: int
    file_size_bytes: int
    columns: list[ColumnProfile]
    candidate_keys: list[str]
    caveats: list[str]
    profiled_at: str  # ISO datetime

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "format": self.format,
            "rows": self.rows,
            "cols": self.cols,
            "file_size_bytes": self.file_size_bytes,
            "columns": [c.to_dict() for c in self.columns],
            "candidate_keys": self.candidate_keys,
            "caveats": self.caveats,
            "profiled_at": self.profiled_at,
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)


@dataclass
class JoinReport:
    """Join coverage analysis between two datasets."""

    left_path: str
    right_path: str
    join_key: str
    left_rows: int
    right_rows: int
    matched_rows: int  # unique keys matched
    left_orphans: int  # unique left keys not in right
    right_orphans: int  # unique right keys not in left
    match_rate_left: float  # matched_left_rows / left_rows
    match_rate_right: float  # matched_right_rows / right_rows
    cardinality: str  # "1:1", "1:N", "M:1", "M:N"
    caveats: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "left_path": self.left_path,
            "right_path": self.right_path,
            "join_key": self.join_key,
            "left_rows": self.left_rows,
            "right_rows": self.right_rows,
            "matched_rows": self.matched_rows,
            "left_orphans": self.left_orphans,
            "right_orphans": self.right_orphans,
            "match_rate_left": round(self.match_rate_left, 4),
            "match_rate_right": round(self.match_rate_right, 4),
            "cardinality": self.cardinality,
            "caveats": self.caveats,
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)


@dataclass
class CleanReport:
    """Summary of a dataset cleaning operation."""

    input_path: str
    output_path: str
    rows_before: int
    rows_after: int
    duplicates_removed: int
    nulls_filled: int
    ops_applied: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_path": self.input_path,
            "output_path": self.output_path,
            "rows_before": self.rows_before,
            "rows_after": self.rows_after,
            "duplicates_removed": self.duplicates_removed,
            "nulls_filled": self.nulls_filled,
            "ops_applied": self.ops_applied,
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)
