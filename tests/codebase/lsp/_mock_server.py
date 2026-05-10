"""Minimal mock LSP server used by integration tests.

Spawned as a subprocess by ``LspClient``.  Implements just enough of the
protocol to respond to ``initialize``, ``textDocument/documentSymbol``, and
``shutdown`` — enough for the bridge round-trip test.

Notifications are silently consumed.
"""

from __future__ import annotations

import sys

from brain.codebase.lsp.protocol import read_message, write_message


def _hierarchical_symbols() -> list[dict]:
    return [
        {
            "name": "greet",
            "kind": 12,  # Function
            "range": {
                "start": {"line": 0, "character": 0},
                "end": {"line": 1, "character": 0},
            },
            "selectionRange": {
                "start": {"line": 0, "character": 4},
                "end": {"line": 0, "character": 9},
            },
            "children": [],
            "detail": "(name: str) -> str",
        },
        {
            "name": "Greeter",
            "kind": 5,  # Class
            "range": {
                "start": {"line": 3, "character": 0},
                "end": {"line": 6, "character": 0},
            },
            "selectionRange": {
                "start": {"line": 3, "character": 6},
                "end": {"line": 3, "character": 13},
            },
            "children": [
                {
                    "name": "say",
                    "kind": 6,  # Method
                    "range": {
                        "start": {"line": 4, "character": 4},
                        "end": {"line": 5, "character": 0},
                    },
                    "selectionRange": {
                        "start": {"line": 4, "character": 8},
                        "end": {"line": 4, "character": 11},
                    },
                    "children": [],
                }
            ],
        },
    ]


def main() -> None:
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer
    while True:
        try:
            msg = read_message(stdin)
        except Exception:
            return
        method = msg.get("method")
        if "id" in msg and method == "initialize":
            write_message(
                stdout,
                {
                    "jsonrpc": "2.0",
                    "id": msg["id"],
                    "result": {"capabilities": {"documentSymbolProvider": True}},
                },
            )
        elif "id" in msg and method == "textDocument/documentSymbol":
            write_message(
                stdout,
                {"jsonrpc": "2.0", "id": msg["id"], "result": _hierarchical_symbols()},
            )
        elif "id" in msg and method == "shutdown":
            write_message(stdout, {"jsonrpc": "2.0", "id": msg["id"], "result": None})
        elif method == "exit":
            return
        # Other notifications (initialized, didOpen, didClose) are ignored.


if __name__ == "__main__":
    main()
