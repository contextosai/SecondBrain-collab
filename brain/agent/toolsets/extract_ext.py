"""Document and web extraction tools for research agents."""

from __future__ import annotations

import csv
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib import request as urlrequest

from brain.ingest.parser import (
    parse_csv,
    parse_docx,
    parse_epub,
    parse_html,
    parse_markdown,
    parse_pdf,
    parse_pptx,
    parse_text,
)

if TYPE_CHECKING:
    from brain.agent.tools import AgentToolRegistry


def register_extraction_tools(registry: "AgentToolRegistry") -> None:
    from brain.agent.tools import ToolSpec

    registry.tools["extract_document"] = ToolSpec(
        name="extract_document",
        description="Extract text and metadata from local documents or a fetched HTML/PDF URL.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "url": {"type": "string"},
            },
        },
        fn=lambda args: _extract_document(args),
    )
    registry.tools["extract_table_data"] = ToolSpec(
        name="extract_table_data",
        description="Extract structured table rows from HTML/CSV sources.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "url": {"type": "string"},
                "table_index": {"type": "integer", "minimum": 0, "maximum": 50},
            },
        },
        fn=lambda args: _extract_table_data(args),
    )


def _extract_document(arguments: dict[str, Any]) -> dict[str, Any]:
    try:
        path = _resolve_input_path(arguments)
        parsed = _parse_document(path)
    except Exception as exc:
        return {"error": str(exc)}
    return {
        "title": parsed.title,
        "doc_type": parsed.doc_type,
        "metadata": parsed.metadata,
        "content": parsed.content,
        "artifacts": [str(path)],
    }


def _extract_table_data(arguments: dict[str, Any]) -> dict[str, Any]:
    try:
        path = _resolve_input_path(arguments)
    except Exception as exc:
        return {"error": str(exc)}
    table_index = int(arguments.get("table_index") or 0)
    suffix = path.suffix.lower()
    try:
        if suffix in {".csv"}:
            return _extract_csv_table(path)
        if suffix in {".html", ".htm"}:
            return _extract_html_table(path, table_index=table_index)
    except Exception as exc:
        return {"error": str(exc)}
    return {"error": f"Table extraction is not supported for {suffix or 'this input'}"}


def _resolve_input_path(arguments: dict[str, Any]) -> Path:
    path_value = str(arguments.get("path", "")).strip()
    url_value = str(arguments.get("url", "")).strip()
    if path_value:
        resolved = Path(path_value).expanduser().resolve()
        if not resolved.exists():
            raise ValueError(f"Path does not exist: {path_value}")
        if not resolved.is_file():
            raise ValueError(f"Path is not a file: {path_value}")
        return resolved
    if not url_value:
        raise ValueError("path or url is required")
    suffix = Path(url_value).suffix or ".html"
    fd, temp_path = tempfile.mkstemp(prefix="sb-extract-", suffix=suffix)
    Path(temp_path).unlink(missing_ok=True)
    with urlrequest.urlopen(url_value, timeout=20) as response:
        raw = response.read()
    path = Path(temp_path)
    path.write_bytes(raw)
    return path


def _parse_document(path: Path):
    suffix = path.suffix.lower()
    if suffix in {".md", ".markdown"}:
        return parse_markdown(path)
    if suffix == ".pdf":
        return parse_pdf(path)
    if suffix in {".txt", ".log"}:
        return parse_text(path)
    if suffix in {".pptx", ".ppt"}:
        return parse_pptx(path)
    if suffix == ".docx":
        return parse_docx(path)
    if suffix in {".html", ".htm"}:
        return parse_html(path)
    if suffix == ".epub":
        return parse_epub(path)
    if suffix == ".csv":
        return parse_csv(path)
    return parse_text(path)


def _extract_csv_table(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8", errors="ignore") as handle:
        reader = csv.reader(handle)
        rows = list(reader)
    if not rows:
        return {"columns": [], "rows": []}
    headers = rows[0]
    return {"columns": headers, "rows": rows[1:], "artifacts": [str(path)]}


def _extract_html_table(path: Path, *, table_index: int) -> dict[str, Any]:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(path.read_text(encoding="utf-8", errors="ignore"), "lxml")
    tables = soup.find_all("table")
    if table_index >= len(tables):
        raise ValueError(f"HTML table index out of range: {table_index}")
    table = tables[table_index]
    rows = []
    for tr in table.find_all("tr"):
        cells = [cell.get_text(" ", strip=True) for cell in tr.find_all(["th", "td"])]
        if cells:
            rows.append(cells)
    headers = rows[0] if rows else []
    data_rows = rows[1:] if len(rows) > 1 else []
    return {"columns": headers, "rows": data_rows, "artifacts": [str(path)]}
