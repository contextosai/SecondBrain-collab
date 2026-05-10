"""Tests for the WorkingSet → CodebaseIndex enrichment."""

from __future__ import annotations

from pathlib import Path

from brain.codebase import CodebaseIndex, WorkingSet, enrich
from brain.codebase.models import CodebaseFile, CodebaseSymbol, SymbolKind


def _file(path: str, *, summary: str | None = None, doc: str | None = None) -> CodebaseFile:
    return CodebaseFile(
        path=path,
        language="python",
        size_bytes=10,
        line_count=2,
        sha256="d" * 64,
        module_dotted=path[:-3].replace("/", "."),
        docstring=doc,
        summary=summary,
    )


def _sym(
    file_path: str, name: str, qualified: str, kind: SymbolKind, line: int = 1
) -> CodebaseSymbol:
    return CodebaseSymbol(
        file_path=file_path,
        name=name,
        qualified_name=qualified,
        kind=kind,
        line_start=line,
        line_end=line + 5,
        is_public=not name.startswith("_"),
    )


def test_enrich_indexed_file_includes_metadata_and_symbols(tmp_path: Path):
    db = tmp_path / "cb.db"
    with CodebaseIndex(db) as idx:
        idx.upsert_file(_file("brain/foo.py", summary="Foo module."))
        idx.replace_symbols(
            "brain/foo.py",
            [
                _sym("brain/foo.py", "FooClass", "FooClass", SymbolKind.CLASS, 1),
                _sym("brain/foo.py", "_helper", "_helper", SymbolKind.FUNCTION, 10),
                _sym("brain/foo.py", "do_stuff", "do_stuff", SymbolKind.FUNCTION, 20),
            ],
        )
        ws = WorkingSet()
        ws.touch_file("brain/foo.py", reason="read")
        ctx = enrich(ws, idx)
        assert len(ctx.files) == 1
        fc = ctx.files[0]
        assert fc.file is not None
        assert fc.file.summary == "Foo module."
        names = {s.name for s in fc.public_symbols}
        # Public-only filter excludes _helper
        assert "FooClass" in names and "do_stuff" in names and "_helper" not in names
        assert ctx.unknown_files == []


def test_enrich_unknown_file(tmp_path: Path):
    db = tmp_path / "cb.db"
    with CodebaseIndex(db) as idx:
        ws = WorkingSet()
        ws.touch_file("ghost.py", reason="read")
        ctx = enrich(ws, idx)
    assert ctx.unknown_files == ["ghost.py"]
    assert ctx.files[0].file is None
    assert ctx.files[0].public_symbols == []


def test_enrich_extra_symbols_when_file_not_in_set(tmp_path: Path):
    db = tmp_path / "cb.db"
    with CodebaseIndex(db) as idx:
        idx.upsert_file(_file("a.py"))
        idx.upsert_file(_file("b.py"))
        idx.replace_symbols("a.py", [_sym("a.py", "A", "A", SymbolKind.CLASS, 1)])
        idx.replace_symbols("b.py", [_sym("b.py", "B", "B", SymbolKind.CLASS, 1)])
        ws = WorkingSet()
        ws.touch_file("a.py")
        ws.touch_symbol("B")  # B lives in b.py, not in working-set files
        ws.touch_symbol("A")  # A lives in a.py — already covered
        ctx = enrich(ws, idx)
    extras = {s.qualified_name for s in ctx.symbols_extra}
    assert extras == {"B"}


def test_to_markdown_handles_empty_set():
    md = enrich(WorkingSet(), _make_empty_index()).to_markdown()
    assert "empty" in md


def test_to_markdown_renders_file_summary_and_symbols(tmp_path: Path):
    db = tmp_path / "cb.db"
    with CodebaseIndex(db) as idx:
        idx.upsert_file(_file("x.py", doc="Does X stuff."))
        idx.replace_symbols("x.py", [_sym("x.py", "doX", "doX", SymbolKind.FUNCTION, 5)])
        ws = WorkingSet()
        ws.touch_file("x.py", reason="edit")
        md = enrich(ws, idx).to_markdown()
    assert "x.py" in md
    assert "Does X stuff." in md
    assert "doX:5" in md
    assert "edit" in md


def _make_empty_index():
    import tempfile

    return CodebaseIndex(Path(tempfile.mkdtemp()) / "empty.db")
