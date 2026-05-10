"""LSP bridge — talk to language servers, get symbols.

Public surface:
- ``LspClient`` — synchronous JSON-RPC client over stdio
- ``LspBridge`` — high-level: server lifecycle + symbol queries
- ``LspServerSpec``, ``available_servers``, ``best_server_for`` — discovery
- ``adapt_document_symbols`` — LSP → ``CodebaseSymbol`` adapter
- ``probe_file`` — one-shot convenience
"""

from __future__ import annotations

from brain.codebase.lsp.adapter import adapt_document_symbols
from brain.codebase.lsp.bridge import LspBridge, LspProbeResult, probe_file
from brain.codebase.lsp.client import LspClient, LspClientError, path_to_uri
from brain.codebase.lsp.protocol import (
    LspProtocolError,
    encode_message,
    read_message,
    write_message,
)
from brain.codebase.lsp.server_detect import (
    LspServerSpec,
    available_servers,
    best_server_for,
)

__all__ = [
    "LspBridge",
    "LspClient",
    "LspClientError",
    "LspProbeResult",
    "LspProtocolError",
    "LspServerSpec",
    "adapt_document_symbols",
    "available_servers",
    "best_server_for",
    "encode_message",
    "path_to_uri",
    "probe_file",
    "read_message",
    "write_message",
]
