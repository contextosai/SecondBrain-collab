"""Adapt LSP DocumentSymbol / SymbolInformation responses to ``CodebaseSymbol``.

LSP servers can return either:
  * ``DocumentSymbol[]`` — hierarchical, has ``range``/``selectionRange``/``children``
  * ``SymbolInformation[]`` — flat, has ``location.range``

We normalise both into our own ``CodebaseSymbol`` shape.
"""

from __future__ import annotations

from typing import Any, Iterable

from brain.codebase.models import CodebaseSymbol, SymbolKind


# LSP SymbolKind enum values (per spec):
# 1=File 2=Module 3=Namespace 4=Package 5=Class 6=Method 7=Property 8=Field
# 9=Constructor 10=Enum 11=Interface 12=Function 13=Variable 14=Constant
# 15=String 16=Number 17=Boolean 18=Array 19=Object 20=Key 21=Null
# 22=EnumMember 23=Struct 24=Event 25=Operator 26=TypeParameter
_LSP_KIND_TO_OURS: dict[int, SymbolKind] = {
    2: SymbolKind.MODULE,
    5: SymbolKind.CLASS,
    6: SymbolKind.METHOD,
    9: SymbolKind.METHOD,  # Constructor
    11: SymbolKind.CLASS,  # Interface
    12: SymbolKind.FUNCTION,
    23: SymbolKind.CLASS,  # Struct
}


def _lsp_kind(kind: Any) -> SymbolKind:
    if isinstance(kind, int):
        return _LSP_KIND_TO_OURS.get(kind, SymbolKind.FUNCTION)
    return SymbolKind.FUNCTION


def _range_lines(rng: dict[str, Any]) -> tuple[int, int]:
    """LSP positions are 0-based; we use 1-based line numbers internally."""
    start = rng.get("start", {}) or {}
    end = rng.get("end", {}) or {}
    return (int(start.get("line", 0)) + 1, int(end.get("line", 0)) + 1)


def _walk_document_symbols(
    nodes: Iterable[dict[str, Any]],
    *,
    file_path: str,
    parent_qualified: str = "",
) -> Iterable[CodebaseSymbol]:
    for node in nodes:
        name = node.get("name") or ""
        if not name:
            continue
        kind_raw = node.get("kind")
        kind = _lsp_kind(kind_raw)
        # Some servers emit kind 12 (function) for top-level defs and 6 (method)
        # only inside classes; we don't second-guess that here.
        rng = node.get("selectionRange") or node.get("range") or {}
        line_start, line_end = _range_lines(node.get("range") or rng)
        qualified = f"{parent_qualified}.{name}" if parent_qualified else name
        yield CodebaseSymbol(
            file_path=file_path,
            name=name,
            qualified_name=qualified,
            kind=kind,
            line_start=line_start,
            line_end=line_end,
            parent_qualified=parent_qualified or None,
            signature=node.get("detail"),
            docstring=None,
            is_public=not name.startswith("_"),
        )
        for child in node.get("children", []) or []:
            yield from _walk_document_symbols(
                [child], file_path=file_path, parent_qualified=qualified
            )


def adapt_document_symbols(
    response: list[dict[str, Any]] | None,
    *,
    file_path: str,
) -> list[CodebaseSymbol]:
    """Convert a ``textDocument/documentSymbol`` response to ``CodebaseSymbol`` list."""
    if not response:
        return []
    if not isinstance(response, list):
        return []

    # SymbolInformation has a flat ``location`` field; DocumentSymbol does not.
    if response and "location" in (response[0] or {}):
        out: list[CodebaseSymbol] = []
        for node in response:
            name = node.get("name") or ""
            if not name:
                continue
            loc = node.get("location") or {}
            rng = loc.get("range") or {}
            line_start, line_end = _range_lines(rng)
            container = node.get("containerName") or None
            qualified = f"{container}.{name}" if container else name
            out.append(
                CodebaseSymbol(
                    file_path=file_path,
                    name=name,
                    qualified_name=qualified,
                    kind=_lsp_kind(node.get("kind")),
                    line_start=line_start,
                    line_end=line_end,
                    parent_qualified=container,
                    signature=None,
                    docstring=None,
                    is_public=not name.startswith("_"),
                )
            )
        return out

    return list(_walk_document_symbols(response, file_path=file_path))
