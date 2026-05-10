"""Structured records for codebase sensor: files and symbols."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Optional


class SymbolKind(str, Enum):
    """Kinds of code symbols the parser recognises."""

    MODULE = "module"
    CLASS = "class"
    FUNCTION = "function"
    METHOD = "method"
    ASYNC_FUNCTION = "async_function"
    ASYNC_METHOD = "async_method"


@dataclass
class CodebaseFile:
    """A single source file recorded in the codebase index."""

    path: str  # repo-relative path, posix-style
    language: str  # e.g. "python"
    size_bytes: int
    line_count: int
    sha256: str
    module_dotted: Optional[str] = None  # e.g. "brain.antahkarana.buddhi.engine"
    docstring: Optional[str] = None
    summary: Optional[str] = None  # LLM-generated module summary, optional
    indexed_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass
class CodebaseSymbol:
    """A named symbol (class, function, method) extracted from a file."""

    file_path: str  # repo-relative path
    name: str  # bare symbol name (e.g. "evaluate_hypotheses")
    qualified_name: str  # dotted: "BuddhiEngine.evaluate_hypotheses"
    kind: SymbolKind
    line_start: int
    line_end: int
    parent_qualified: Optional[str] = None  # e.g. "BuddhiEngine" for a method
    signature: Optional[str] = None  # rendered argument list
    docstring: Optional[str] = None
    is_public: bool = True  # False if name starts with underscore
