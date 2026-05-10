"""Tests for CodebaseIndex persistence and search."""

from __future__ import annotations

from pathlib import Path

from brain.codebase.index import CodebaseIndex
from brain.codebase.models import CodebaseFile, CodebaseSymbol, SymbolKind


def _file(path: str = "pkg/mod.py", sha: str = "a" * 64) -> CodebaseFile:
    return CodebaseFile(
        path=path,
        language="python",
        size_bytes=100,
        line_count=10,
        sha256=sha,
        module_dotted="pkg.mod",
        docstring="module doc",
    )


def _sym(
    name: str = "f",
    qualified: str | None = None,
    kind: SymbolKind = SymbolKind.FUNCTION,
    file_path: str = "pkg/mod.py",
) -> CodebaseSymbol:
    return CodebaseSymbol(
        file_path=file_path,
        name=name,
        qualified_name=qualified or name,
        kind=kind,
        line_start=1,
        line_end=5,
        is_public=not name.startswith("_"),
    )


def test_upsert_and_get_file(tmp_path: Path):
    db = tmp_path / "codebase.db"
    with CodebaseIndex(db) as idx:
        idx.upsert_file(_file())
        f = idx.get_file("pkg/mod.py")
        assert f is not None
        assert f.sha256 == "a" * 64
        assert f.module_dotted == "pkg.mod"

        # upsert with new sha updates row
        idx.upsert_file(_file(sha="b" * 64))
        assert idx.file_sha("pkg/mod.py") == "b" * 64


def test_replace_symbols_atomic(tmp_path: Path):
    db = tmp_path / "codebase.db"
    with CodebaseIndex(db) as idx:
        idx.upsert_file(_file())
        idx.replace_symbols(
            "pkg/mod.py",
            [_sym("foo"), _sym("bar")],
        )
        assert idx.stats().symbol_count == 2
        # replace with a single symbol — old two are gone
        idx.replace_symbols("pkg/mod.py", [_sym("baz")])
        assert idx.stats().symbol_count == 1


def test_search_by_substring_and_kind(tmp_path: Path):
    db = tmp_path / "codebase.db"
    with CodebaseIndex(db) as idx:
        idx.upsert_file(_file())
        idx.replace_symbols(
            "pkg/mod.py",
            [
                _sym("MyClass", kind=SymbolKind.CLASS),
                _sym("my_function", kind=SymbolKind.FUNCTION),
                _sym("_private", kind=SymbolKind.FUNCTION),
            ],
        )
        hits = idx.search_symbols("my")
        names = {h.symbol.name for h in hits}
        assert "MyClass" in names and "my_function" in names

        cls_hits = idx.search_symbols("my", kind="class")
        assert {h.symbol.name for h in cls_hits} == {"MyClass"}


def test_cascade_delete_on_file(tmp_path: Path):
    db = tmp_path / "codebase.db"
    with CodebaseIndex(db) as idx:
        idx.upsert_file(_file())
        idx.replace_symbols("pkg/mod.py", [_sym("foo"), _sym("bar")])
        assert idx.stats().symbol_count == 2
        idx.delete_file("pkg/mod.py")
        s = idx.stats()
        assert s.file_count == 0
        assert s.symbol_count == 0


def test_set_summary(tmp_path: Path):
    db = tmp_path / "codebase.db"
    with CodebaseIndex(db) as idx:
        idx.upsert_file(_file())
        idx.set_summary("pkg/mod.py", "My synth summary")
        assert idx.get_file("pkg/mod.py").summary == "My synth summary"


def test_known_paths_and_stats(tmp_path: Path):
    db = tmp_path / "codebase.db"
    with CodebaseIndex(db) as idx:
        idx.upsert_file(_file("a.py"))
        idx.upsert_file(_file("b.py"))
        idx.replace_symbols("a.py", [_sym("x", file_path="a.py")])
        idx.replace_symbols(
            "b.py",
            [_sym("C", kind=SymbolKind.CLASS, file_path="b.py")],
        )
        assert idx.known_paths() == {"a.py", "b.py"}
        stats = idx.stats()
        assert stats.file_count == 2
        assert stats.symbol_count == 2
        assert stats.by_kind.get("function") == 1
        assert stats.by_kind.get("class") == 1


def test_multiple_index_connections_share_busy_timeout(tmp_path: Path):
    db = tmp_path / "codebase.db"
    with CodebaseIndex(db) as writer:
        writer.upsert_file(_file())

        with CodebaseIndex(db) as reader:
            assert reader.stats().file_count == 1
            assert reader._conn.execute("PRAGMA busy_timeout").fetchone()[0] == 30000
