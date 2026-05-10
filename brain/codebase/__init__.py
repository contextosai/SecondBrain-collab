"""SecondBrain codebase sensor — bring the working repo into the brain.

Public surface:
- ``CodebaseFile``, ``CodebaseSymbol`` — structured records
- ``CodebaseSensor`` — directory walker + parser
- ``CodebaseIndex`` — SQLite-backed store with search
- ``ChittaCodeBridge`` — promotes module-level summaries into Chitta
- ``WorkingSet`` — live per-run set of files/symbols touched
- ``WorkingSetContext`` / ``enrich`` — index-joined view of the working set
"""

from __future__ import annotations

from brain.codebase.auto_context import (
    ContextDocument,
    PackageSummary,
    build_context_document,
)
from brain.codebase.bridge import ChittaCodeBridge
from brain.codebase.context import (
    FileContext,
    WorkingSetContext,
    enrich,
)
from brain.codebase.index import CodebaseIndex, IndexStats
from brain.codebase.models import CodebaseFile, CodebaseSymbol, SymbolKind
from brain.codebase.sensor import CodebaseSensor, SensorReport
from brain.codebase.working_set import (
    WorkingSet,
    WorkingSetEntry,
    WorkingSetSnapshot,
)

__all__ = [
    "ChittaCodeBridge",
    "CodebaseFile",
    "CodebaseIndex",
    "CodebaseSensor",
    "CodebaseSymbol",
    "ContextDocument",
    "FileContext",
    "IndexStats",
    "PackageSummary",
    "SensorReport",
    "SymbolKind",
    "WorkingSet",
    "WorkingSetContext",
    "WorkingSetEntry",
    "WorkingSetSnapshot",
    "build_context_document",
    "enrich",
]
