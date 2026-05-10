"""JSON-RPC framing helpers for the LSP wire protocol.

LSP frames each message with HTTP-style headers followed by JSON. The only
required header is ``Content-Length`` (in bytes of the payload).  This module
provides synchronous read/write primitives that operate on any binary stream.
"""

from __future__ import annotations

import json
from typing import Any, BinaryIO


class LspProtocolError(Exception):
    """Malformed LSP frame on the wire."""


def encode_message(payload: dict[str, Any]) -> bytes:
    """Serialize a JSON-RPC message into a framed LSP byte string."""
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
    return header + body


def write_message(stream: BinaryIO, payload: dict[str, Any]) -> None:
    """Serialize and flush a single message to ``stream``."""
    stream.write(encode_message(payload))
    stream.flush()


def _read_headers(stream: BinaryIO) -> dict[str, str]:
    """Read header lines until the blank separator. Returns lower-cased names."""
    headers: dict[str, str] = {}
    while True:
        line = stream.readline()
        if not line:
            raise LspProtocolError("unexpected EOF while reading headers")
        if line in (b"\r\n", b"\n"):
            return headers
        # tolerate either \r\n or \n line endings
        text = line.rstrip(b"\r\n").decode("ascii", errors="strict")
        if ":" not in text:
            raise LspProtocolError(f"malformed header line: {text!r}")
        name, _, value = text.partition(":")
        headers[name.strip().lower()] = value.strip()


def read_message(stream: BinaryIO) -> dict[str, Any]:
    """Read one framed JSON-RPC message from ``stream``.

    Raises ``LspProtocolError`` if the frame is malformed or EOF arrives
    mid-message.
    """
    headers = _read_headers(stream)
    if "content-length" not in headers:
        raise LspProtocolError("missing Content-Length header")
    try:
        length = int(headers["content-length"])
    except ValueError as exc:
        raise LspProtocolError(f"invalid Content-Length: {headers['content-length']!r}") from exc
    body = stream.read(length)
    if len(body) != length:
        raise LspProtocolError(f"short read: wanted {length} bytes, got {len(body)}")
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LspProtocolError(f"invalid JSON body: {exc}") from exc
