"""Python AST-based parser that extracts symbols from a source file."""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path
from typing import Iterable, Optional

from brain.codebase.models import CodebaseFile, CodebaseSymbol, SymbolKind


def _render_signature(node: ast.AST) -> str:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        try:
            return f"({ast.unparse(node.args)})"
        except Exception:
            return "(...)"
    return ""


def _walk_class_body(
    cls_node: ast.ClassDef,
    file_path: str,
    parent_dotted: str,
) -> Iterable[CodebaseSymbol]:
    cls_qualified = f"{parent_dotted}.{cls_node.name}" if parent_dotted else cls_node.name
    yield CodebaseSymbol(
        file_path=file_path,
        name=cls_node.name,
        qualified_name=cls_qualified,
        kind=SymbolKind.CLASS,
        line_start=cls_node.lineno,
        line_end=getattr(cls_node, "end_lineno", cls_node.lineno) or cls_node.lineno,
        parent_qualified=parent_dotted or None,
        signature=None,
        docstring=ast.get_docstring(cls_node),
        is_public=not cls_node.name.startswith("_"),
    )
    for child in cls_node.body:
        if isinstance(child, ast.ClassDef):
            yield from _walk_class_body(child, file_path, cls_qualified)
        elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            kind = (
                SymbolKind.ASYNC_METHOD
                if isinstance(child, ast.AsyncFunctionDef)
                else SymbolKind.METHOD
            )
            yield CodebaseSymbol(
                file_path=file_path,
                name=child.name,
                qualified_name=f"{cls_qualified}.{child.name}",
                kind=kind,
                line_start=child.lineno,
                line_end=getattr(child, "end_lineno", child.lineno) or child.lineno,
                parent_qualified=cls_qualified,
                signature=_render_signature(child),
                docstring=ast.get_docstring(child),
                is_public=not child.name.startswith("_"),
            )


def parse_python_source(
    source: str,
    *,
    file_path: str,
    module_dotted: Optional[str] = None,
) -> tuple[Optional[str], list[CodebaseSymbol]]:
    """Parse Python source. Returns (module_docstring, symbols).

    Returns ``(None, [])`` if the source has a syntax error.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None, []

    module_doc = ast.get_docstring(tree)
    symbols: list[CodebaseSymbol] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            symbols.extend(_walk_class_body(node, file_path, parent_dotted=""))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            kind = (
                SymbolKind.ASYNC_FUNCTION
                if isinstance(node, ast.AsyncFunctionDef)
                else SymbolKind.FUNCTION
            )
            symbols.append(
                CodebaseSymbol(
                    file_path=file_path,
                    name=node.name,
                    qualified_name=node.name,
                    kind=kind,
                    line_start=node.lineno,
                    line_end=getattr(node, "end_lineno", node.lineno) or node.lineno,
                    parent_qualified=None,
                    signature=_render_signature(node),
                    docstring=ast.get_docstring(node),
                    is_public=not node.name.startswith("_"),
                )
            )
    return module_doc, symbols


def make_codebase_file(
    *,
    repo_root: Path,
    abs_path: Path,
    module_dotted: Optional[str],
    docstring: Optional[str],
) -> CodebaseFile:
    """Build a CodebaseFile record by reading on-disk metadata."""
    rel = abs_path.relative_to(repo_root).as_posix()
    raw = abs_path.read_bytes()
    text = raw.decode("utf-8", errors="replace")
    return CodebaseFile(
        path=rel,
        language="python",
        size_bytes=len(raw),
        line_count=text.count("\n") + (0 if text.endswith("\n") else 1),
        sha256=hashlib.sha256(raw).hexdigest(),
        module_dotted=module_dotted,
        docstring=docstring,
    )


def derive_module_dotted(rel_path: str) -> Optional[str]:
    """Derive a Python dotted module name from a repo-relative path.

    ``brain/antahkarana/buddhi/engine.py`` → ``brain.antahkarana.buddhi.engine``.
    Returns ``None`` for non-.py files or files that aren't importable modules
    (e.g. anything outside a package — no ``__init__.py`` in the chain).
    """
    if not rel_path.endswith(".py"):
        return None
    parts = rel_path[:-3].split("/")
    if not parts:
        return None
    if parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts:
        return None
    return ".".join(parts)
