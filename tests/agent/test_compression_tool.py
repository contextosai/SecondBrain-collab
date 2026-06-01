"""Tests for the expand_digest retrieval tool (reversibility loop)."""

from __future__ import annotations

import types
from unittest.mock import Mock

from brain.agent.toolsets.compression import _expand_digest, register_compression_tools
from brain.kernel.compression import get_reversible_store, make_restore_marker


def _make_registry():
    from brain.agent.tools import AgentToolRegistry
    from brain.config import get_settings

    return AgentToolRegistry(
        settings=get_settings(),
        retriever=Mock(),
        event_log=Mock(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
    )


def _stash(payload: str) -> str:
    return get_reversible_store().stash(payload)


def test_registration_adds_expand_digest_tool():
    registry = types.SimpleNamespace(tools={})
    register_compression_tools(registry)  # type: ignore[arg-type]
    assert "expand_digest" in registry.tools
    spec = registry.tools["expand_digest"]
    assert spec.name == "expand_digest"
    assert "digest_ref" in spec.parameters["properties"]
    assert spec.parameters["required"] == ["digest_ref"]


def test_expand_digest_round_trips_via_marker():
    payload = "the full original tool output " * 50
    h = _stash(payload)
    marker = make_restore_marker(h, "412 rows omitted")
    result = _expand_digest({"digest_ref": marker})
    assert result["found"] is True
    assert result["total_chars"] == len(payload)
    assert payload.startswith(result["content"])


def test_expand_digest_accepts_bare_hash():
    payload = "x" * 100
    h = _stash(payload)
    result = _expand_digest({"digest_ref": h})
    assert result["found"] is True
    assert result["content"] == payload


def test_expand_digest_is_paged():
    payload = "abcdefghij" * 2000  # 20k chars
    h = _stash(payload)
    first = _expand_digest({"digest_ref": h, "offset": 0, "limit": 5000})
    assert first["returned_chars"] == 5000
    assert first["truncated"] is True
    assert first["next_offset"] == 5000
    second = _expand_digest({"digest_ref": h, "offset": first["next_offset"], "limit": 5000})
    assert second["offset"] == 5000
    assert payload[5000:10000] == second["content"]


def test_expand_digest_limit_is_capped():
    payload = "y" * 50000
    h = _stash(payload)
    result = _expand_digest({"digest_ref": h, "limit": 999999})
    assert result["returned_chars"] <= 20000


def test_expand_digest_miss_is_not_found():
    result = _expand_digest({"digest_ref": "ffffffffffff"})
    assert result["found"] is False
    assert "error" in result


def test_expand_digest_requires_ref():
    result = _expand_digest({"digest_ref": "  "})
    assert result["found"] is False


def _is_registered(registry) -> bool:
    # Non-core tools are partitioned into the deferred catalog (discoverable
    # via `tool_search`, loaded on demand) rather than the always-on surface.
    return "expand_digest" in registry.tools or "expand_digest" in registry._deferred_tools


def test_tool_is_gated_off_by_default(monkeypatch):
    monkeypatch.delenv("SB_COMPRESS_TOOL_OUTPUT", raising=False)
    registry = _make_registry()
    assert not _is_registered(registry)


def test_tool_is_registered_when_enabled(monkeypatch):
    monkeypatch.setenv("SB_COMPRESS_TOOL_OUTPUT", "1")
    registry = _make_registry()
    assert _is_registered(registry)
