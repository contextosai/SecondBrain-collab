"""Tests for code tools and analyzer."""

from __future__ import annotations

import textwrap


from brain.agent.toolsets.code import _edit_file
from brain.code.analyzer import analyze_file, analyze_python_file, list_directory


def test_analyze_python_file(tmp_path):
    src = tmp_path / "example.py"
    src.write_text(
        textwrap.dedent('''\
        import os
        from pathlib import Path

        def hello(name: str) -> str:
            """Say hello."""
            if name:
                return f"Hello, {name}"
            return "Hello"

        class Greeter:
            """A greeter class."""

            def greet(self, name: str) -> str:
                return hello(name)

            async def async_greet(self, name: str) -> str:
                return hello(name)
    ''')
    )
    result = analyze_python_file(src)
    assert result.language == "python"
    assert result.line_count > 0
    assert len(result.imports) == 2
    assert result.imports[0].module == "os"
    assert result.imports[1].is_from is True
    assert len(result.functions) == 1
    assert result.functions[0].name == "hello"
    assert result.functions[0].complexity >= 2  # if branch
    assert len(result.classes) == 1
    assert result.classes[0].name == "Greeter"
    assert len(result.classes[0].methods) == 2
    assert any(m.is_async for m in result.classes[0].methods)
    assert not result.errors


def test_analyze_python_file_rich_symbol_graph(tmp_path):
    src = tmp_path / "rich.py"
    src.write_text(
        textwrap.dedent(
            '''\
            """Module summary."""

            import json as js
            from collections.abc import Iterable as Iter
            from . import sibling

            CONSTANT: int = 3

            def outer(x: int, *args: str, flag: bool = False, **kwargs: object) -> str:
                """Outer docs."""

                def inner(y: int) -> int:
                    return y if flag else x

                match x:
                    case 1:
                        return str(inner(x))
                    case _:
                        return js.dumps(list(args))


            class Parent(Base):
                class Child:
                    def leaf(self):
                        return "leaf"

                async def method(self, values: Iter[int]) -> None:
                    assert values
        '''
        )
    )

    result = analyze_python_file(src)
    symbols = {symbol.qualified_name: symbol for symbol in result.symbols}

    assert result.module_docstring == "Module summary."
    assert result.dependencies == ["collections", "json"]
    assert result.imports[0].aliases == {"json": "js"}
    assert result.imports[1].aliases == {"Iterable": "Iter"}
    assert result.imports[2].level == 1

    assert [assignment.name for assignment in result.assignments] == ["CONSTANT"]
    assert result.assignments[0].annotation == "int"
    assert result.assignments[0].is_constant is True

    assert len(result.functions) == 1
    assert result.functions[0].qualified_name == "outer"
    assert result.functions[0].returns == "str"
    assert "*args" in result.functions[0].args
    assert "**kwargs" in result.functions[0].args
    assert result.functions[0].signature
    assert "flag: bool" in result.functions[0].signature
    assert "False" in result.functions[0].signature

    assert symbols["outer.inner"].kind == "nested_function"
    assert symbols["outer"].complexity == 3
    assert symbols["outer.inner"].complexity == 2
    assert symbols["Parent"].kind == "class"
    assert symbols["Parent.Child"].parent == "Parent"
    assert symbols["Parent.Child.leaf"].kind == "method"
    assert symbols["Parent.method"].kind == "async_method"
    assert result.classes[0].qualified_name == "Parent"
    assert result.classes[0].nested_classes[0].qualified_name == "Parent.Child"

    assert result.metrics["functions"] == 1
    assert result.metrics["classes"] == 2
    assert result.metrics["methods"] == 2
    assert result.metrics["nested_functions"] == 1
    assert result.metrics["max_complexity"] >= 3


def test_analyze_file_nonpython(tmp_path):
    src = tmp_path / "script.sh"
    src.write_text("#!/bin/bash\necho hello\n")
    result = analyze_file(src)
    assert result.language == "shell"
    assert result.line_count == 2


def test_analyze_file_syntax_error(tmp_path):
    src = tmp_path / "bad.py"
    src.write_text("def broken(\n")
    result = analyze_python_file(src)
    assert len(result.errors) > 0
    assert "SyntaxError" in result.errors[0]


def test_list_directory(tmp_path):
    (tmp_path / "a.py").write_text("pass")
    (tmp_path / "b.txt").write_text("hello")
    sub = tmp_path / "sub"
    sub.mkdir()
    entries = list_directory(tmp_path)
    names = {e["name"] for e in entries}
    assert "a.py" in names
    assert "b.txt" in names
    assert "sub" in names
    dir_entry = next(e for e in entries if e["name"] == "sub")
    assert dir_entry["type"] == "directory"


def test_list_directory_glob(tmp_path):
    (tmp_path / "a.py").write_text("pass")
    (tmp_path / "b.txt").write_text("hello")
    entries = list_directory(tmp_path, glob_pattern="*.py")
    assert len(entries) == 1
    assert entries[0]["name"] == "a.py"


def test_analyze_result_to_dict(tmp_path):
    src = tmp_path / "simple.py"
    src.write_text("x = 1\n")
    result = analyze_file(src)
    d = result.to_dict()
    assert "path" in d
    assert "language" in d
    assert d["language"] == "python"
    assert isinstance(d["functions"], list)
    assert isinstance(d["classes"], list)
    assert isinstance(d["imports"], list)


# ---- edit_file tool tests ----


def test_edit_file_replace(tmp_path):
    f = tmp_path / "hello.py"
    f.write_text("def hello():\n    return 'world'\n")
    result = _edit_file({"path": str(f), "old_string": "'world'", "new_string": "'universe'"})
    assert result["mode"] == "replace"
    assert result["replacements"] == 1
    assert "'universe'" in f.read_text()


def test_edit_file_replace_all(tmp_path):
    f = tmp_path / "dup.txt"
    f.write_text("foo bar foo baz foo\n")
    result = _edit_file(
        {"path": str(f), "old_string": "foo", "new_string": "qux", "replace_all": True}
    )
    assert result["mode"] == "replace"
    assert result["replacements"] == 3
    assert f.read_text() == "qux bar qux baz qux\n"


def test_edit_file_ambiguity_error(tmp_path):
    f = tmp_path / "dup.txt"
    f.write_text("foo bar foo\n")
    result = _edit_file({"path": str(f), "old_string": "foo", "new_string": "qux"})
    assert "error" in result
    assert "matches 2 locations" in result["error"]


def test_edit_file_not_found(tmp_path):
    result = _edit_file(
        {"path": str(tmp_path / "missing.txt"), "old_string": "x", "new_string": "y"}
    )
    assert "error" in result
    assert "not found" in result["error"].lower()


def test_edit_file_old_string_not_found(tmp_path):
    f = tmp_path / "hello.txt"
    f.write_text("hello world\n")
    result = _edit_file({"path": str(f), "old_string": "nonexistent", "new_string": "replaced"})
    assert "error" in result
    assert "not found" in result["error"]


def test_edit_file_insert_mode(tmp_path):
    f = tmp_path / "lines.txt"
    f.write_text("line1\nline2\nline3\n")
    result = _edit_file(
        {"path": str(f), "old_string": "", "new_string": "inserted", "insert_line": 2}
    )
    assert result["mode"] == "insert"
    assert result["line"] == 2
    content = f.read_text()
    lines = content.splitlines()
    assert lines[0] == "line1"
    assert lines[1] == "inserted"
    assert lines[2] == "line2"
