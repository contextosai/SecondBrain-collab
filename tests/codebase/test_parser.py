"""Tests for the AST parser."""

from __future__ import annotations

import textwrap

from brain.codebase.models import SymbolKind
from brain.codebase.parser import derive_module_dotted, parse_python_source


def test_parse_module_with_classes_and_functions():
    src = textwrap.dedent(
        '''
        """Top-level module docstring."""

        def top_level(a, b=1):
            """Top function."""
            return a + b


        async def top_async():
            return 1


        class Alpha:
            """A class."""

            def method(self, x):
                """Method doc."""
                return x

            async def amethod(self):
                return 1

            class Inner:
                def inner_method(self):
                    return 2


        def _private():
            return 0
        '''
    )
    doc, symbols = parse_python_source(src, file_path="pkg/mod.py")
    assert doc == "Top-level module docstring."
    names = {s.qualified_name: s for s in symbols}
    assert "top_level" in names
    assert names["top_level"].kind is SymbolKind.FUNCTION
    assert names["top_async"].kind is SymbolKind.ASYNC_FUNCTION
    assert names["Alpha"].kind is SymbolKind.CLASS
    assert names["Alpha.method"].kind is SymbolKind.METHOD
    assert names["Alpha.amethod"].kind is SymbolKind.ASYNC_METHOD
    assert names["Alpha.Inner"].kind is SymbolKind.CLASS
    assert names["Alpha.Inner.inner_method"].parent_qualified == "Alpha.Inner"
    assert names["_private"].is_public is False
    # signatures carry the arg list
    assert "a" in (names["top_level"].signature or "")


def test_parse_syntax_error_returns_empty():
    doc, symbols = parse_python_source("def broken(:\n    pass\n", file_path="x.py")
    assert doc is None
    assert symbols == []


def test_derive_module_dotted():
    assert derive_module_dotted("brain/cli/codebase_cmd.py") == "brain.cli.codebase_cmd"
    assert derive_module_dotted("brain/codebase/__init__.py") == "brain.codebase"
    assert derive_module_dotted("README.md") is None
    assert derive_module_dotted("scripts/do_thing.py") == "scripts.do_thing"
