"""Tests for the auto-context document generator."""

from __future__ import annotations

from pathlib import Path

from brain.codebase import CodebaseIndex, build_context_document
from brain.codebase.models import CodebaseFile, CodebaseSymbol, SymbolKind


def _file(path: str, *, summary: str | None = None) -> CodebaseFile:
    return CodebaseFile(
        path=path,
        language="python",
        size_bytes=10,
        line_count=10,
        sha256="e" * 64,
        module_dotted=path[:-3].replace("/", ".").removesuffix(".__init__"),
        docstring=None,
        summary=summary,
    )


def _sym(file_path: str, name: str) -> CodebaseSymbol:
    return CodebaseSymbol(
        file_path=file_path,
        name=name,
        qualified_name=name,
        kind=SymbolKind.FUNCTION,
        line_start=1,
        line_end=2,
        is_public=not name.startswith("_"),
    )


def _populate(idx: CodebaseIndex) -> None:
    idx.upsert_file(_file("brain/foo/a.py", summary="Foo A module."))
    idx.upsert_file(_file("brain/foo/b.py", summary="Foo B module."))
    idx.upsert_file(_file("brain/bar/x.py", summary="Bar X."))
    idx.upsert_file(_file("scripts/run.py"))
    idx.replace_symbols(
        "brain/foo/a.py", [_sym("brain/foo/a.py", n) for n in ["alpha", "beta", "gamma"]]
    )
    idx.replace_symbols("brain/foo/b.py", [_sym("brain/foo/b.py", "only_one")])
    idx.replace_symbols("brain/bar/x.py", [_sym("brain/bar/x.py", "x_thing")])


def test_packages_grouped_by_top_level(tmp_path: Path):
    db = tmp_path / "cb.db"
    with CodebaseIndex(db) as idx:
        _populate(idx)
        doc = build_context_document(idx, repo_root=tmp_path, recent_commits=0)
    names = {p.name for p in doc.packages}
    assert {"brain", "scripts"} <= names
    brain_pkg = next(p for p in doc.packages if p.name == "brain")
    assert brain_pkg.file_count == 3
    assert brain_pkg.total_symbols == 5  # 3 + 1 + 1


def test_top_modules_ranked_by_symbol_count(tmp_path: Path):
    db = tmp_path / "cb.db"
    with CodebaseIndex(db) as idx:
        _populate(idx)
        doc = build_context_document(idx, repo_root=tmp_path, max_top_modules=2, recent_commits=0)
    top_paths = [m.path for m in doc.top_modules]
    assert top_paths[0] == "brain/foo/a.py"  # 3 public symbols → wins
    assert len(doc.top_modules) == 2


def test_focus_filters_modules(tmp_path: Path):
    db = tmp_path / "cb.db"
    with CodebaseIndex(db) as idx:
        _populate(idx)
        doc = build_context_document(idx, repo_root=tmp_path, focus="bar", recent_commits=0)
    paths = {m.path for m in doc.top_modules}
    assert paths == {"brain/bar/x.py"}
    assert doc.focus == "bar"


def test_to_markdown_contains_expected_sections(tmp_path: Path):
    db = tmp_path / "cb.db"
    with CodebaseIndex(db) as idx:
        _populate(idx)
        doc = build_context_document(idx, repo_root=tmp_path, recent_commits=0)
    md = doc.to_markdown()
    assert "# Codebase Context" in md
    assert "Top-level packages" in md
    assert "Notable modules" in md
    assert "brain/" in md
    assert "Foo A module." in md


def test_to_markdown_focus_in_title(tmp_path: Path):
    db = tmp_path / "cb.db"
    with CodebaseIndex(db) as idx:
        _populate(idx)
        doc = build_context_document(idx, repo_root=tmp_path, focus="foo", recent_commits=0)
    md = doc.to_markdown()
    assert "focus: `foo`" in md


def test_recent_commits_skipped_when_not_a_git_repo(tmp_path: Path):
    db = tmp_path / "cb.db"
    with CodebaseIndex(db) as idx:
        _populate(idx)
        doc = build_context_document(idx, repo_root=tmp_path, recent_commits=5)
    assert doc.recent_commits == []


def test_to_dict_round_trip(tmp_path: Path):
    db = tmp_path / "cb.db"
    with CodebaseIndex(db) as idx:
        _populate(idx)
        doc = build_context_document(idx, repo_root=tmp_path, recent_commits=0)
    d = doc.to_dict()
    assert d["file_count"] == 4
    assert d["symbol_count"] == 5
    assert any(p["name"] == "brain" for p in d["packages"])
