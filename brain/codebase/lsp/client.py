"""Synchronous LSP client over stdio.

Spawns a language server subprocess, drives the JSON-RPC handshake, and
exposes a tiny request surface (``document_symbol``).  Messages are framed by
``protocol.read_message`` / ``write_message``.

Threading model: a background reader thread pulls messages off the server's
stdout and dispatches them into either the response-future map (for matched
request IDs) or a notifications queue.  Public methods are synchronous and
block on ``Future.result(timeout)``.
"""

from __future__ import annotations

import logging
import subprocess
import threading
from concurrent.futures import Future
from pathlib import Path
from typing import Any, BinaryIO, Optional
from urllib.parse import quote

from brain.codebase.lsp.protocol import (
    LspProtocolError,
    read_message,
    write_message,
)

log = logging.getLogger(__name__)


def path_to_uri(path: Path | str) -> str:
    """Convert a filesystem path to a ``file://`` URI."""
    p = Path(path).resolve()
    return "file://" + quote(p.as_posix(), safe="/")


class LspClientError(Exception):
    """Raised for client-side or server-error responses."""


class LspClient:
    """Minimal synchronous LSP client."""

    def __init__(
        self,
        command: list[str],
        *,
        cwd: Optional[Path] = None,
        request_timeout_s: float = 30.0,
    ) -> None:
        self.command = list(command)
        self.cwd = Path(cwd) if cwd else None
        self.request_timeout_s = request_timeout_s
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._reader: Optional[threading.Thread] = None
        self._next_id = 1
        self._id_lock = threading.Lock()
        self._pending: dict[int, Future[Any]] = {}
        self._pending_lock = threading.Lock()
        self._stop = threading.Event()
        self._initialized = False

    # ── lifecycle ───────────────────────────────────────────────────────

    def start(self) -> None:
        """Spawn the server subprocess and start the reader thread."""
        if self._proc is not None:
            return
        self._proc = subprocess.Popen(
            self.command,
            cwd=str(self.cwd) if self.cwd else None,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
        self._reader = threading.Thread(target=self._read_loop, daemon=True, name="lsp-reader")
        self._reader.start()

    def _stdout(self) -> BinaryIO:
        assert self._proc and self._proc.stdout
        return self._proc.stdout

    def _stdin(self) -> BinaryIO:
        assert self._proc and self._proc.stdin
        return self._proc.stdin

    def _read_loop(self) -> None:
        try:
            while not self._stop.is_set():
                msg = read_message(self._stdout())
                self._dispatch(msg)
        except (LspProtocolError, OSError, ValueError) as exc:
            log.debug("lsp reader exiting: %s", exc)
            with self._pending_lock:
                pending = list(self._pending.values())
                self._pending.clear()
            for fut in pending:
                if not fut.done():
                    fut.set_exception(LspClientError(f"server stream closed: {exc}"))

    def _dispatch(self, msg: dict[str, Any]) -> None:
        if "id" in msg and ("result" in msg or "error" in msg):
            req_id = msg["id"]
            with self._pending_lock:
                fut = self._pending.pop(req_id, None)
            if fut is None:
                return
            if "error" in msg:
                err = msg["error"]
                fut.set_exception(
                    LspClientError(f"server error {err.get('code')}: {err.get('message')}")
                )
            else:
                fut.set_result(msg.get("result"))
        # Notifications and server-initiated requests are dropped silently.

    # ── request / notification primitives ───────────────────────────────

    def _send_request(self, method: str, params: dict[str, Any]) -> Any:
        if self._proc is None:
            raise LspClientError("client not started")
        with self._id_lock:
            req_id = self._next_id
            self._next_id += 1
        fut: Future[Any] = Future()
        with self._pending_lock:
            self._pending[req_id] = fut
        write_message(
            self._stdin(),
            {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params},
        )
        try:
            return fut.result(timeout=self.request_timeout_s)
        except TimeoutError as exc:
            with self._pending_lock:
                self._pending.pop(req_id, None)
            raise LspClientError(f"request {method!r} timed out") from exc

    def _send_notification(self, method: str, params: dict[str, Any]) -> None:
        if self._proc is None:
            raise LspClientError("client not started")
        write_message(
            self._stdin(),
            {"jsonrpc": "2.0", "method": method, "params": params},
        )

    # ── high-level operations ──────────────────────────────────────────

    def initialize(self, root_path: Optional[Path] = None) -> dict[str, Any]:
        root_uri = path_to_uri(root_path) if root_path else None
        params = {
            "processId": None,
            "rootUri": root_uri,
            "capabilities": {
                "textDocument": {
                    "documentSymbol": {
                        "hierarchicalDocumentSymbolSupport": True,
                    },
                },
            },
        }
        result = self._send_request("initialize", params)
        self._send_notification("initialized", {})
        self._initialized = True
        return result or {}

    def did_open(self, file_path: Path, language_id: str = "python") -> None:
        text = Path(file_path).read_text(encoding="utf-8", errors="replace")
        self._send_notification(
            "textDocument/didOpen",
            {
                "textDocument": {
                    "uri": path_to_uri(file_path),
                    "languageId": language_id,
                    "version": 1,
                    "text": text,
                }
            },
        )

    def did_close(self, file_path: Path) -> None:
        self._send_notification(
            "textDocument/didClose",
            {"textDocument": {"uri": path_to_uri(file_path)}},
        )

    def document_symbol(self, file_path: Path) -> list[dict[str, Any]]:
        result = self._send_request(
            "textDocument/documentSymbol",
            {"textDocument": {"uri": path_to_uri(file_path)}},
        )
        return result or []

    def shutdown(self) -> None:
        if self._proc is None:
            return
        try:
            if self._initialized:
                try:
                    self._send_request("shutdown", {})
                except LspClientError:
                    pass
                try:
                    self._send_notification("exit", {})
                except LspClientError:
                    pass
        finally:
            self._stop.set()
            try:
                self._proc.terminate()
                self._proc.wait(timeout=2)
            except (subprocess.TimeoutExpired, OSError):
                try:
                    self._proc.kill()
                except OSError:
                    pass
            self._proc = None

    def __enter__(self) -> "LspClient":
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.shutdown()
