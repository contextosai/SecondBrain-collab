"""Tests for the LSP-symbol → CodebaseSymbol adapter."""

from __future__ import annotations

from brain.codebase.lsp import adapt_document_symbols
from brain.codebase.models import SymbolKind


def _doc_symbol(
    name: str,
    kind: int,
    line: int,
    end_line: int | None = None,
    children: list[dict] | None = None,
    detail: str | None = None,
) -> dict:
    return {
        "name": name,
        "kind": kind,
        "range": {
            "start": {"line": line, "character": 0},
            "end": {"line": end_line if end_line is not None else line, "character": 0},
        },
        "selectionRange": {
            "start": {"line": line, "character": 0},
            "end": {"line": line, "character": len(name)},
        },
        "children": children or [],
        "detail": detail,
    }


def test_empty_response_returns_empty_list():
    assert adapt_document_symbols(None, file_path="x.py") == []
    assert adapt_document_symbols([], file_path="x.py") == []


def test_document_symbol_flat_top_level():
    response = [
        _doc_symbol("greet", kind=12, line=4, end_line=6, detail="(name: str) -> str"),
        _doc_symbol("Greeter", kind=5, line=10, end_line=20),
    ]
    syms = adapt_document_symbols(response, file_path="pkg/mod.py")
    assert len(syms) == 2
    by_name = {s.name: s for s in syms}
    assert by_name["greet"].kind is SymbolKind.FUNCTION
    assert by_name["greet"].line_start == 5  # 0-based 4 → 1-based 5
    assert by_name["greet"].line_end == 7
    assert by_name["greet"].signature == "(name: str) -> str"
    assert by_name["Greeter"].kind is SymbolKind.CLASS


def test_document_symbol_nested_children_get_qualified_names():
    response = [
        _doc_symbol(
            "Outer",
            kind=5,
            line=0,
            end_line=20,
            children=[
                _doc_symbol("method_a", kind=6, line=2),
                _doc_symbol(
                    "Inner",
                    kind=5,
                    line=10,
                    end_line=20,
                    children=[_doc_symbol("inner_method", kind=6, line=12)],
                ),
            ],
        )
    ]
    syms = adapt_document_symbols(response, file_path="pkg/mod.py")
    qualified = {s.qualified_name: s for s in syms}
    assert "Outer" in qualified
    assert "Outer.method_a" in qualified
    assert "Outer.Inner" in qualified
    assert "Outer.Inner.inner_method" in qualified
    assert qualified["Outer.method_a"].parent_qualified == "Outer"
    assert qualified["Outer.Inner.inner_method"].parent_qualified == "Outer.Inner"


def test_symbol_information_response_uses_container_name():
    response = [
        {
            "name": "do_thing",
            "kind": 12,
            "location": {
                "uri": "file:///tmp/x.py",
                "range": {
                    "start": {"line": 9, "character": 0},
                    "end": {"line": 14, "character": 0},
                },
            },
            "containerName": "MyClass",
        },
        {
            "name": "_private",
            "kind": 12,
            "location": {
                "uri": "file:///tmp/x.py",
                "range": {
                    "start": {"line": 20, "character": 0},
                    "end": {"line": 22, "character": 0},
                },
            },
        },
    ]
    syms = adapt_document_symbols(response, file_path="x.py")
    assert syms[0].qualified_name == "MyClass.do_thing"
    assert syms[0].parent_qualified == "MyClass"
    assert syms[0].line_start == 10
    assert syms[1].is_public is False


def test_unknown_kind_falls_back_to_function():
    response = [_doc_symbol("weird", kind=99, line=0)]
    syms = adapt_document_symbols(response, file_path="x.py")
    assert syms[0].kind is SymbolKind.FUNCTION
