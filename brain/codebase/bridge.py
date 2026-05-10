"""ChittaCodeBridge — promote module summaries from the codebase index into Chitta."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

from brain.codebase.index import CodebaseIndex
from brain.codebase.models import CodebaseFile

log = logging.getLogger(__name__)


@dataclass
class PromotionReport:
    files_considered: int = 0
    files_promoted: int = 0
    files_skipped: int = 0


class ChittaCodeBridge:
    """Promotes module-level summaries (or docstrings) into Chitta as ``code`` memories.

    Bridge keeps Chitta lean — only one memory per source file, content is the
    module summary (LLM-generated when available, else docstring), metadata
    carries path + module dotted name + sha256 so the cognitive layers can pivot
    back to the index for finer detail.
    """

    def __init__(self, index: CodebaseIndex, chitta_store: object) -> None:
        self.index = index
        self.chitta = chitta_store

    def _content_for(self, file: CodebaseFile) -> Optional[str]:
        if file.summary and file.summary.strip():
            return file.summary.strip()
        if file.docstring and file.docstring.strip():
            return file.docstring.strip()
        return None

    def promote_file(self, file_path: str) -> Optional[str]:
        """Promote a single file's summary into Chitta. Returns the new memory id."""
        file = self.index.get_file(file_path)
        if file is None:
            return None
        content = self._content_for(file)
        if not content:
            return None
        metadata = {
            "kind": "code.module",
            "path": file.path,
            "module": file.module_dotted,
            "sha256": file.sha256,
            "language": file.language,
            "source": "codebase_sensor",
        }
        memory_id = self.chitta.store(  # type: ignore[attr-defined]
            content=content,
            store_type="code",
            metadata=metadata,
            importance=0.6,
        )
        return memory_id

    def promote_all(self, *, limit: Optional[int] = None) -> PromotionReport:
        """Promote every file in the index that has a usable summary or docstring."""
        report = PromotionReport()
        paths = sorted(self.index.known_paths())
        if limit is not None:
            paths = paths[:limit]
        for path in paths:
            report.files_considered += 1
            promoted = self.promote_file(path)
            if promoted:
                report.files_promoted += 1
            else:
                report.files_skipped += 1
        return report
