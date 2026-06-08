"""MCP-tool tests for ``secondbrain_memory_feedback``.

Exercises the agent-facing trust-feedback surface via the same direct-import
pattern used for other secondbrain_* MCP tools (see test_autodata_mcp.py).
The underlying loop is unit-tested in test_feedback_trust.py; here we verify
the MCP wrapper: id path, query-resolution path, and argument validation.
"""

from __future__ import annotations

import json

import pytest

from brain.mcp import cc_server
from brain.memory import LongTermMemory, content_hash
from tests.memory.helpers import memory_store

pytestmark = [pytest.mark.slow]


def _parse(raw: str) -> dict:
    """Extract the trailing ```json block from a tool response."""
    assert not raw.startswith("[secondbrain_memory_feedback error]"), raw
    block = raw.split("```json", 1)[1].split("```", 1)[0]
    return json.loads(block)


def _seed(store, content: str) -> LongTermMemory:
    return store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="fact",
            content=content,
            content_hash=content_hash(content),
        )
    )


def test_mcp_tool_registered():
    fn = getattr(cc_server, "secondbrain_memory_feedback", None)
    assert callable(fn)
    assert fn.__doc__ and "trust" in fn.__doc__.lower()


def test_feedback_by_memory_id(test_env):
    _ = test_env
    store = memory_store()
    mem = _seed(store, "Qdrant requires named vectors in version 1.17.")
    payload = _parse(cc_server.secondbrain_memory_feedback(memory_id=mem.memory_id, helpful=True))
    assert payload["memory_id"] == mem.memory_id
    assert payload["helpful_count"] == 1
    assert payload["trust_score"] > 0.5
    assert payload["resolved_from_query"] is False
    # Persisted on the same store the helper uses.
    assert store.ltm_get(mem.memory_id).helpful_count == 1


def test_feedback_unhelpful_lowers_trust(test_env):
    _ = test_env
    store = memory_store()
    mem = _seed(store, "The decay half-life is 90 days for important memories.")
    payload = _parse(cc_server.secondbrain_memory_feedback(memory_id=mem.memory_id, helpful=False))
    assert payload["unhelpful_count"] == 1
    assert payload["trust_score"] < 0.5


def test_feedback_resolves_by_query(test_env):
    _ = test_env
    store = memory_store()
    mem = _seed(store, "Embeddings are batched fifty per request to the worker.")
    payload = _parse(
        cc_server.secondbrain_memory_feedback(query="batched embeddings worker", helpful=True)
    )
    assert payload["memory_id"] == mem.memory_id
    assert payload["resolved_from_query"] is True
    assert payload["helpful_count"] == 1


def test_requires_id_or_query(test_env):
    _ = test_env
    out = cc_server.secondbrain_memory_feedback()
    assert out.startswith("[secondbrain_memory_feedback error]")
    assert "required" in out


def test_unknown_memory_id_errors(test_env):
    _ = test_env
    _ = memory_store()  # ensure store/migrations initialised
    out = cc_server.secondbrain_memory_feedback(memory_id="ltm_missing", helpful=True)
    assert out.startswith("[secondbrain_memory_feedback error]")
