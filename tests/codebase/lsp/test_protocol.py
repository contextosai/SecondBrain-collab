"""Tests for LSP wire framing."""

from __future__ import annotations

import io

import pytest

from brain.codebase.lsp import (
    LspProtocolError,
    encode_message,
    read_message,
    write_message,
)


def test_encode_includes_correct_content_length():
    payload = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    framed = encode_message(payload)
    header, _, body = framed.partition(b"\r\n\r\n")
    expected_len = str(len(body)).encode("ascii")
    assert b"Content-Length: " + expected_len in header


def test_round_trip_via_io_buffer():
    payload = {"jsonrpc": "2.0", "id": 7, "result": {"ok": True, "n": 42}}
    buf = io.BytesIO()
    write_message(buf, payload)
    buf.seek(0)
    decoded = read_message(buf)
    assert decoded == payload


def test_read_handles_lf_only_line_endings():
    body = b'{"jsonrpc":"2.0","id":1,"result":null}'
    raw = b"Content-Length: %d\n\n" % len(body) + body
    buf = io.BytesIO(raw)
    decoded = read_message(buf)
    assert decoded["id"] == 1


def test_read_eof_during_headers_raises():
    buf = io.BytesIO(b"")
    with pytest.raises(LspProtocolError):
        read_message(buf)


def test_read_missing_content_length_raises():
    buf = io.BytesIO(b"X-Foo: bar\r\n\r\n{}")
    with pytest.raises(LspProtocolError):
        read_message(buf)


def test_read_short_body_raises():
    raw = b"Content-Length: 50\r\n\r\n{}"
    with pytest.raises(LspProtocolError):
        read_message(io.BytesIO(raw))


def test_read_invalid_json_raises():
    body = b"not json at all"
    raw = b"Content-Length: %d\r\n\r\n" % len(body) + body
    with pytest.raises(LspProtocolError):
        read_message(io.BytesIO(raw))


def test_two_messages_back_to_back():
    a = encode_message({"id": 1, "result": "first"})
    b = encode_message({"id": 2, "result": "second"})
    buf = io.BytesIO(a + b)
    assert read_message(buf)["result"] == "first"
    assert read_message(buf)["result"] == "second"
