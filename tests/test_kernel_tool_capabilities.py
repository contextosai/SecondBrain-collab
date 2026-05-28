"""Tests for :class:`brain.kernel.contracts.ToolCapabilities` value type.

Covers the four-hint dataclass itself: factory presets, serialisation
round-trips, frozen-ness, SafetyClass derivation, and the
:func:`infer_capabilities_from_name` heuristic used by the ``@tool``
decorator.
"""

from __future__ import annotations

import dataclasses

import pytest

from brain.kernel.contracts import (
    SafetyClass,
    ToolCapabilities,
    infer_capabilities_from_name,
)


# ---------------------------------------------------------------------------
# Field defaults
# ---------------------------------------------------------------------------


def test_default_caps_are_conservative_no_op():
    """Default capabilities describe a non-destructive, idempotent, closed-world tool."""

    caps = ToolCapabilities()
    assert caps.is_destructive is False
    assert caps.is_idempotent is True
    assert caps.is_read_only is False
    assert caps.is_open_world is False


def test_frozen_dataclass_rejects_mutation():
    caps = ToolCapabilities()
    with pytest.raises(dataclasses.FrozenInstanceError):
        caps.is_destructive = True  # type: ignore[misc]


def test_equality_and_hashing_works():
    """Frozen dataclasses are hashable — needed for use in sets/dict keys."""

    a = ToolCapabilities.safe_read()
    b = ToolCapabilities.safe_read()
    c = ToolCapabilities.destructive_write()
    assert a == b
    assert hash(a) == hash(b)
    assert a != c
    assert {a, b, c} == {a, c}


# ---------------------------------------------------------------------------
# Factory presets
# ---------------------------------------------------------------------------


def test_safe_read_preset():
    caps = ToolCapabilities.safe_read()
    assert caps.is_read_only is True
    assert caps.is_destructive is False
    assert caps.is_idempotent is True
    assert caps.is_open_world is False


def test_destructive_write_preset():
    caps = ToolCapabilities.destructive_write()
    assert caps.is_destructive is True
    assert caps.is_idempotent is False
    assert caps.is_read_only is False
    assert caps.is_open_world is False


def test_local_write_preset():
    """local_write mutates but is recoverable; *not* destructive."""

    caps = ToolCapabilities.local_write()
    assert caps.is_destructive is False
    assert caps.is_idempotent is False
    assert caps.is_read_only is False
    assert caps.is_open_world is False


def test_network_read_preset_marks_open_world():
    caps = ToolCapabilities.network_read()
    assert caps.is_open_world is True
    assert caps.is_read_only is True
    assert caps.is_idempotent is True
    assert caps.is_destructive is False


def test_network_write_preset_marks_destructive_and_open_world():
    caps = ToolCapabilities.network_write()
    assert caps.is_open_world is True
    assert caps.is_destructive is True
    assert caps.is_idempotent is False
    assert caps.is_read_only is False


# ---------------------------------------------------------------------------
# Serialisation
# ---------------------------------------------------------------------------


def test_to_dict_uses_python_snake_case_keys():
    caps = ToolCapabilities.destructive_write()
    assert caps.to_dict() == {
        "is_destructive": True,
        "is_idempotent": False,
        "is_read_only": False,
        "is_open_world": False,
    }


def test_to_mcp_annotations_uses_mcp_spec_camelcase_keys():
    """MCP spec mandates camelCase ``destructiveHint`` / ``readOnlyHint`` / etc."""

    caps = ToolCapabilities.network_read()
    annotations = caps.to_mcp_annotations()
    assert annotations == {
        "destructiveHint": False,
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": True,
    }


def test_to_dict_from_dict_roundtrip_preserves_all_hints():
    for caps in [
        ToolCapabilities(),
        ToolCapabilities.safe_read(),
        ToolCapabilities.destructive_write(),
        ToolCapabilities.local_write(),
        ToolCapabilities.network_read(),
        ToolCapabilities.network_write(),
    ]:
        assert ToolCapabilities.from_dict(caps.to_dict()) == caps


def test_from_dict_tolerates_missing_keys_with_field_defaults():
    """Partial dicts use the dataclass field defaults for absent hints."""

    caps = ToolCapabilities.from_dict({"is_destructive": True})
    assert caps.is_destructive is True
    assert caps.is_idempotent is True  # field default
    assert caps.is_read_only is False
    assert caps.is_open_world is False


def test_from_dict_with_none_returns_default():
    assert ToolCapabilities.from_dict(None) == ToolCapabilities()


def test_from_dict_with_empty_dict_returns_default():
    assert ToolCapabilities.from_dict({}) == ToolCapabilities()


# ---------------------------------------------------------------------------
# MCP-shape parsing
# ---------------------------------------------------------------------------


def test_from_mcp_annotations_reads_all_four_hints():
    caps = ToolCapabilities.from_mcp_annotations(
        {
            "destructiveHint": True,
            "readOnlyHint": False,
            "idempotentHint": False,
            "openWorldHint": True,
        }
    )
    assert caps == ToolCapabilities(
        is_destructive=True,
        is_idempotent=False,
        is_read_only=False,
        is_open_world=True,
    )


def test_from_mcp_annotations_treats_missing_hints_as_defaults():
    """Per MCP spec, missing hints are NOT errors — fall back to defaults."""

    caps = ToolCapabilities.from_mcp_annotations({"destructiveHint": True})
    assert caps.is_destructive is True
    assert caps.is_idempotent is True  # field default — *not* set by server
    assert caps.is_read_only is False
    assert caps.is_open_world is False


def test_from_mcp_annotations_with_none_returns_default():
    assert ToolCapabilities.from_mcp_annotations(None) == ToolCapabilities()


def test_to_mcp_annotations_inverse_of_from_mcp_annotations():
    for caps in [
        ToolCapabilities(),
        ToolCapabilities.safe_read(),
        ToolCapabilities.destructive_write(),
        ToolCapabilities.network_write(),
    ]:
        assert ToolCapabilities.from_mcp_annotations(caps.to_mcp_annotations()) == caps


# ---------------------------------------------------------------------------
# SafetyClass derivation
# ---------------------------------------------------------------------------


def test_from_safety_class_read_only_is_safe_read():
    caps = ToolCapabilities.from_safety_class(SafetyClass.READ_ONLY)
    assert caps == ToolCapabilities.safe_read()


def test_from_safety_class_local_write_with_idempotent_false_matches_preset():
    """The :meth:`local_write` preset assumes non-idempotent mutation; ToolSpec's
    ``idempotent`` flag is independent of safety_class, so the spec → caps
    derivation honours it. When the caller passes ``idempotent=False`` the
    result matches the preset exactly."""

    caps = ToolCapabilities.from_safety_class(SafetyClass.LOCAL_WRITE, idempotent=False)
    assert caps == ToolCapabilities.local_write()


def test_from_safety_class_local_write_default_is_idempotent():
    """Default LOCAL_WRITE derivation keeps idempotent=True (e.g. upsert)."""

    caps = ToolCapabilities.from_safety_class(SafetyClass.LOCAL_WRITE)
    assert caps.is_idempotent is True
    assert caps.is_destructive is False
    assert caps.is_read_only is False
    assert caps.is_open_world is False


def test_from_safety_class_network_is_open_world_read():
    """NETWORK in the existing safety-class ladder is read-shaped (web.fetch)."""

    caps = ToolCapabilities.from_safety_class(SafetyClass.NETWORK)
    assert caps.is_open_world is True
    assert caps.is_read_only is True
    assert caps.is_destructive is False


def test_from_safety_class_destructive_is_destructive_write():
    caps = ToolCapabilities.from_safety_class(SafetyClass.DESTRUCTIVE)
    assert caps == ToolCapabilities.destructive_write()


def test_from_safety_class_respects_idempotent_kwarg():
    """A LOCAL_WRITE with idempotent=False still mutates locally and is not idempotent."""

    caps = ToolCapabilities.from_safety_class(SafetyClass.LOCAL_WRITE, idempotent=False)
    assert caps.is_idempotent is False
    assert caps.is_destructive is False


# ---------------------------------------------------------------------------
# Heuristic name inference
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "search",
        "vault_search",
        "memory.search",
        "list_files",
        "get_user",
        "find_chunk",
        "read_file",
        "fetch_url",
        "lookup_decision",
        "show_status",
        "describe_table",
        "view_record",
        "query_db",
        "peek_queue",
        "head_log",
        "inspect_blob",
    ],
)
def test_infer_capabilities_read_names_get_safe_read(name):
    caps = infer_capabilities_from_name(name)
    assert caps == ToolCapabilities.safe_read(), name


def test_infer_capabilities_needs_approval_overrides_to_destructive_write():
    """needs_approval=True always wins, even if the name looks read-shaped."""

    caps = infer_capabilities_from_name("search", needs_approval=True)
    assert caps == ToolCapabilities.destructive_write()


def test_infer_capabilities_unknown_name_falls_through_to_default():
    caps = infer_capabilities_from_name("ingest_blob")
    assert caps == ToolCapabilities()


def test_infer_capabilities_is_case_insensitive():
    caps = infer_capabilities_from_name("VaultSearch")
    assert caps == ToolCapabilities.safe_read()
