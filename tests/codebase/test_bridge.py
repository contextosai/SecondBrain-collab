"""Tests for ChittaCodeBridge — promotion into Chitta."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from brain.codebase.bridge import ChittaCodeBridge
from brain.codebase.index import CodebaseIndex
from brain.codebase.models import CodebaseFile


@dataclass
class _Captured:
    content: str
    store_type: str
    metadata: dict[str, Any]
    importance: float | None


class _FakeChitta:
    def __init__(self) -> None:
        self.records: list[_Captured] = []

    def store(
        self,
        content: str,
        store_type: str,
        metadata: dict[str, Any] | None = None,
        importance: float | None = None,
        source_impulse_id: str | None = None,
    ) -> str:
        self.records.append(_Captured(content, store_type, metadata or {}, importance))
        return f"mem{len(self.records)}"


def _file(path: str, *, docstring: str | None = None, summary: str | None = None) -> CodebaseFile:
    return CodebaseFile(
        path=path,
        language="python",
        size_bytes=10,
        line_count=2,
        sha256="c" * 64,
        module_dotted=path[:-3].replace("/", "."),
        docstring=docstring,
        summary=summary,
    )


def test_promote_prefers_summary_over_docstring(tmp_path: Path):
    db = tmp_path / "cb.db"
    fake = _FakeChitta()
    with CodebaseIndex(db) as idx:
        idx.upsert_file(_file("pkg/a.py", docstring="docs", summary="LLM summary"))
        bridge = ChittaCodeBridge(idx, fake)
        mem_id = bridge.promote_file("pkg/a.py")
    assert mem_id == "mem1"
    assert fake.records[0].content == "LLM summary"
    assert fake.records[0].store_type == "code"
    assert fake.records[0].metadata["path"] == "pkg/a.py"
    assert fake.records[0].metadata["kind"] == "code.module"
    assert fake.records[0].metadata["source"] == "codebase_sensor"


def test_promote_falls_back_to_docstring(tmp_path: Path):
    db = tmp_path / "cb.db"
    fake = _FakeChitta()
    with CodebaseIndex(db) as idx:
        idx.upsert_file(_file("pkg/a.py", docstring="docs only"))
        bridge = ChittaCodeBridge(idx, fake)
        bridge.promote_file("pkg/a.py")
    assert fake.records[0].content == "docs only"


def test_promote_skips_when_no_content(tmp_path: Path):
    db = tmp_path / "cb.db"
    fake = _FakeChitta()
    with CodebaseIndex(db) as idx:
        idx.upsert_file(_file("pkg/a.py"))  # no docstring, no summary
        bridge = ChittaCodeBridge(idx, fake)
        mem_id = bridge.promote_file("pkg/a.py")
    assert mem_id is None
    assert fake.records == []


def test_promote_all_counts(tmp_path: Path):
    db = tmp_path / "cb.db"
    fake = _FakeChitta()
    with CodebaseIndex(db) as idx:
        idx.upsert_file(_file("a.py", docstring="a"))
        idx.upsert_file(_file("b.py", summary="b"))
        idx.upsert_file(_file("c.py"))  # no content
        bridge = ChittaCodeBridge(idx, fake)
        report = bridge.promote_all()
    assert report.files_considered == 3
    assert report.files_promoted == 2
    assert report.files_skipped == 1
