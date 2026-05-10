"""High-level façade: spin up an LSP server, fetch symbols for a file, return CodebaseSymbols.

Use this when the AST parser's coverage is insufficient — for example when
you want richer signature info or non-Python languages.  The bridge is *not*
a drop-in replacement for the AST parser: it adds a real subprocess
dependency and round-trip latency.  Treat it as opt-in.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from brain.codebase.lsp.adapter import adapt_document_symbols
from brain.codebase.lsp.client import LspClient, LspClientError
from brain.codebase.lsp.server_detect import LspServerSpec, best_server_for
from brain.codebase.models import CodebaseSymbol

log = logging.getLogger(__name__)


@dataclass
class LspProbeResult:
    """Outcome of a one-shot bridge invocation."""

    server: Optional[LspServerSpec]
    symbols: list[CodebaseSymbol]
    error: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.error is None and self.server is not None


class LspBridge:
    """Manages the lifecycle of one LSP server for repeated symbol queries."""

    def __init__(
        self,
        server: LspServerSpec,
        *,
        repo_root: Optional[Path] = None,
        request_timeout_s: float = 30.0,
    ) -> None:
        self.server = server
        self.repo_root = Path(repo_root).resolve() if repo_root else None
        self._client = LspClient(
            server.command,
            cwd=self.repo_root,
            request_timeout_s=request_timeout_s,
        )
        self._started = False

    @classmethod
    def auto(
        cls,
        language: str = "python",
        *,
        repo_root: Optional[Path] = None,
    ) -> Optional["LspBridge"]:
        """Pick the best installed server for ``language`` and return a bridge.

        Returns ``None`` if no server is available — callers should fall back
        to the AST parser.
        """
        spec = best_server_for(language)
        if spec is None:
            return None
        return cls(spec, repo_root=repo_root)

    def start(self) -> None:
        if self._started:
            return
        self._client.start()
        self._client.initialize(root_path=self.repo_root)
        self._started = True

    def stop(self) -> None:
        if not self._started:
            return
        self._client.shutdown()
        self._started = False

    def symbols(self, file_path: Path, language_id: str = "python") -> list[CodebaseSymbol]:
        """Fetch symbols for ``file_path`` from the language server."""
        if not self._started:
            self.start()
        path = Path(file_path).resolve()
        rel = (
            path.relative_to(self.repo_root).as_posix()
            if self.repo_root and path.is_relative_to(self.repo_root)
            else path.as_posix()
        )
        self._client.did_open(path, language_id=language_id)
        try:
            raw = self._client.document_symbol(path)
        finally:
            try:
                self._client.did_close(path)
            except LspClientError:
                pass
        return adapt_document_symbols(raw, file_path=rel)

    def __enter__(self) -> "LspBridge":
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()


def probe_file(
    file_path: Path,
    *,
    language: str = "python",
    repo_root: Optional[Path] = None,
) -> LspProbeResult:
    """Convenience: one-shot symbol fetch with auto-detected server."""
    bridge = LspBridge.auto(language=language, repo_root=repo_root)
    if bridge is None:
        return LspProbeResult(server=None, symbols=[], error="no LSP server installed")
    try:
        with bridge:
            syms = bridge.symbols(file_path, language_id=language)
        return LspProbeResult(server=bridge.server, symbols=syms)
    except LspClientError as exc:
        return LspProbeResult(server=bridge.server, symbols=[], error=str(exc))
