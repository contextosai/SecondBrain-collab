"""Auto-detect language servers available on PATH."""

from __future__ import annotations

import shutil
from dataclasses import dataclass


@dataclass(frozen=True)
class LspServerSpec:
    """How to launch a particular LSP server."""

    name: str  # short identifier (e.g. "pyright")
    language: str  # source language (e.g. "python")
    command: list[str]  # argv list to spawn the server


# Known servers, in priority order per language.
_KNOWN_SERVERS: tuple[LspServerSpec, ...] = (
    LspServerSpec("basedpyright", "python", ["basedpyright-langserver", "--stdio"]),
    LspServerSpec("pyright", "python", ["pyright-langserver", "--stdio"]),
    LspServerSpec("pylsp", "python", ["pylsp"]),
    LspServerSpec("ruff", "python", ["ruff", "server"]),
    LspServerSpec("gopls", "go", ["gopls", "serve"]),
    LspServerSpec("rust-analyzer", "rust", ["rust-analyzer"]),
    LspServerSpec(
        "typescript-language-server", "typescript", ["typescript-language-server", "--stdio"]
    ),
)


def available_servers(language: str | None = None) -> list[LspServerSpec]:
    """Return all known servers whose binary is on PATH, optionally filtered by language."""
    out: list[LspServerSpec] = []
    for spec in _KNOWN_SERVERS:
        if language and spec.language != language:
            continue
        if shutil.which(spec.command[0]) is not None:
            out.append(spec)
    return out


def best_server_for(language: str) -> LspServerSpec | None:
    """Return the highest-priority installed server for ``language`` (or None)."""
    servers = available_servers(language)
    return servers[0] if servers else None
