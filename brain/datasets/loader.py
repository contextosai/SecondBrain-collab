"""Unified dataset file loader — CSV, TSV, Excel, JSON, JSONL → list[dict]."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

_SUPPORTED_FORMATS = {
    ".csv": "csv",
    ".tsv": "tsv",
    ".txt": "csv",  # treat as CSV
    ".xlsx": "excel",
    ".xls": "excel",
    ".json": "json",
    ".jsonl": "jsonl",
    ".ndjson": "jsonl",
}


def load_dataset(path: str | Path) -> tuple[list[dict[str, Any]], str]:
    """Load a dataset file into a list of dicts.

    Returns:
        (rows, format_name) where format_name is one of
        "csv", "tsv", "excel", "json", "jsonl".

    Raises:
        ValueError: if the file format is not supported or the file is not found.
    """
    p = Path(path)
    if not p.exists():
        raise ValueError(f"File not found: {p}")

    suffix = p.suffix.lower()
    fmt = _SUPPORTED_FORMATS.get(suffix)

    if fmt is None:
        # Try sniffing
        fmt = _sniff_format(p)

    if fmt in ("csv", "tsv"):
        delimiter = "\t" if fmt == "tsv" else ","
        rows = _load_csv(p, delimiter=delimiter)
    elif fmt == "excel":
        rows = _load_excel(p)
    elif fmt == "json":
        rows = _load_json(p)
    elif fmt == "jsonl":
        rows = _load_jsonl(p)
    else:
        # Default: try CSV
        rows = _load_csv(p, delimiter=",")
        fmt = "csv"

    return rows, fmt


def _sniff_format(path: Path) -> str:
    """Sniff the file format from content."""
    try:
        sample = path.read_text(encoding="utf-8-sig", errors="replace")[:512]
        if sample.strip().startswith("{") or sample.strip().startswith("["):
            return "json"
        if "\t" in sample.split("\n")[0]:
            return "tsv"
        return "csv"
    except Exception:
        return "csv"


def _load_csv(path: Path, delimiter: str = ",") -> list[dict[str, Any]]:
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
        # Sniff for dialect
        sample = f.read(4096)
        f.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=f"{delimiter},\t|;")
            dialect.delimiter = delimiter  # honour explicit delimiter
        except csv.Error:
            dialect = csv.excel
            dialect.delimiter = delimiter
        reader = csv.DictReader(f, dialect=dialect)
        return [dict(row) for row in reader]


def _load_excel(path: Path) -> list[dict[str, Any]]:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise ImportError("openpyxl is required to load Excel files") from exc

    wb = load_workbook(path, read_only=True, data_only=True)
    ws = wb.active
    raw_rows = list(ws.iter_rows(values_only=True))
    wb.close()

    if not raw_rows:
        return []

    # First row is header
    headers = [str(c) if c is not None else f"col_{i}" for i, c in enumerate(raw_rows[0])]
    rows = []
    for raw in raw_rows[1:]:
        row_dict = {}
        for i, val in enumerate(raw):
            key = headers[i] if i < len(headers) else f"col_{i}"
            row_dict[key] = val
        rows.append(row_dict)
    return rows


def _load_json(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    data = json.loads(text)
    if isinstance(data, list):
        return [_flatten_to_dict(item) for item in data]
    if isinstance(data, dict):
        # Wrap single object in a list
        return [data]
    raise ValueError(f"JSON file must contain an array or object, got {type(data)}")


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        rows.append(json.loads(line))
    return rows


def _flatten_to_dict(item: Any) -> dict[str, Any]:
    if isinstance(item, dict):
        return item
    return {"value": item}
