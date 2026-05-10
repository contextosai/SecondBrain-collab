"""Structured logging + trace_id ContextVar correlation."""

from __future__ import annotations

import io
import json
import logging

import pytest
from fastapi.testclient import TestClient

from brain.serve import create_serve_app
from brain.serve.logging_setup import (
    configure_logging,
    current_trace_id,
    reset_trace_id,
    set_trace_id,
)

pytestmark = [pytest.mark.integration]


_TOKEN = "logging-test-token"


# ── ContextVar plumbing ─────────────────────────────────────────────────────


def test_current_trace_id_is_none_outside_a_request():
    assert current_trace_id() is None


def test_set_and_reset_trace_id_round_trip():
    assert current_trace_id() is None
    token = set_trace_id("traj_abc123")
    assert current_trace_id() == "traj_abc123"
    reset_trace_id(token)
    assert current_trace_id() is None


def test_set_trace_id_is_isolated_per_async_context():
    # ContextVars copy on task creation — set in one context, doesn't leak.
    import asyncio

    async def inner_with_id():
        token = set_trace_id("inner_traj")
        try:
            assert current_trace_id() == "inner_traj"
        finally:
            reset_trace_id(token)

    async def parent():
        outer_token = set_trace_id("outer_traj")
        try:
            await asyncio.create_task(inner_with_id())
            # Outer context unaffected by the inner task's set/reset.
            assert current_trace_id() == "outer_traj"
        finally:
            reset_trace_id(outer_token)

    asyncio.run(parent())


# ── Filter injection ────────────────────────────────────────────────────────


def test_log_records_carry_trace_id_when_set(caplog):
    """A ``logger.info`` call from inside a trace_id context produces a
    record whose ``trace_id`` attribute is the active value."""
    configure_logging(force=True)
    logger = logging.getLogger("test.trace.injection")

    with caplog.at_level(logging.INFO):
        token = set_trace_id("traj_zyzzyx")
        try:
            logger.info("inside trace context")
        finally:
            reset_trace_id(token)

    records = [r for r in caplog.records if r.message == "inside trace context"]
    assert records, "log record was not captured"
    assert records[0].trace_id == "traj_zyzzyx"


def test_log_records_get_empty_trace_id_outside_context(caplog):
    configure_logging(force=True)
    logger = logging.getLogger("test.trace.empty")

    with caplog.at_level(logging.INFO):
        logger.info("outside any trace context")

    records = [r for r in caplog.records if r.message == "outside any trace context"]
    assert records
    assert records[0].trace_id == ""


# ── JSON formatter ──────────────────────────────────────────────────────────


def test_json_formatter_emits_one_line_per_record(monkeypatch):
    """When ``SB_LOG_FORMAT=json`` is set, the configured formatter emits
    JSON with the Memory API's stable schema."""
    monkeypatch.setenv("SB_LOG_FORMAT", "json")
    configure_logging(force=True)

    # Capture from the root handler we just installed by swapping its stream.
    root = logging.getLogger()
    sb_handler = next(h for h in root.handlers if getattr(h, "_sb_installed", False))
    buf = io.StringIO()
    sb_handler.stream = buf

    logger = logging.getLogger("test.json.output")
    token = set_trace_id("traj_jsontest")
    try:
        logger.info("structured emission", extra={"top_k": 5})
    finally:
        reset_trace_id(token)

    line = buf.getvalue().strip().splitlines()[-1]
    payload = json.loads(line)
    assert payload["msg"] == "structured emission"
    assert payload["level"] == "INFO"
    assert payload["logger"] == "test.json.output"
    assert payload["trace_id"] == "traj_jsontest"
    assert payload["top_k"] == 5
    assert "ts" in payload


def test_json_formatter_includes_exception_info(monkeypatch):
    monkeypatch.setenv("SB_LOG_FORMAT", "json")
    configure_logging(force=True)
    root = logging.getLogger()
    sb_handler = next(h for h in root.handlers if getattr(h, "_sb_installed", False))
    buf = io.StringIO()
    sb_handler.stream = buf

    logger = logging.getLogger("test.json.exc")
    try:
        raise ValueError("kaboom")
    except ValueError:
        logger.exception("caught")

    line = buf.getvalue().strip().splitlines()[-1]
    payload = json.loads(line)
    assert payload["msg"] == "caught"
    # python-json-logger renders ``exc_info`` into ``exc_info`` or ``exc``
    assert any(k in payload for k in ("exc_info", "exc"))


# ── Middleware ──────────────────────────────────────────────────────────────


@pytest.fixture
def client(test_env):
    _ = test_env
    return TestClient(create_serve_app(auth_token=_TOKEN, enforce_approvals=False))


def test_middleware_generates_trace_id_when_none_supplied(client):
    r = client.get("/health")
    assert r.status_code == 200
    trace_id = r.headers.get("X-SB-Trace-ID", "")
    assert trace_id.startswith("traj_"), f"unexpected trace_id: {trace_id!r}"
    assert len(trace_id) > 5


def test_middleware_preserves_caller_supplied_trace_id(client):
    """If the caller already has a trace_id (e.g. correlating across hops),
    the middleware should preserve it rather than minting a new one."""
    r = client.get("/health", headers={"X-SB-Trace-ID": "traj_provided123"})
    assert r.status_code == 200
    assert r.headers["X-SB-Trace-ID"] == "traj_provided123"


def test_middleware_accepts_x_request_id_alias(client):
    r = client.get("/health", headers={"X-Request-ID": "req_abc"})
    assert r.headers["X-SB-Trace-ID"] == "req_abc"


def test_two_concurrent_requests_get_different_trace_ids(client):
    """Each request mints its own trace_id — there's no cross-request leak."""
    r1 = client.get("/health")
    r2 = client.get("/health")
    assert r1.headers["X-SB-Trace-ID"] != r2.headers["X-SB-Trace-ID"]
