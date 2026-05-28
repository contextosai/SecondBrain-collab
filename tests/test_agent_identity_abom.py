"""Unit tests for :mod:`brain.agent_identity.abom`.

Pure value-type checks — no I/O, no crypto. We pin the enum string
values because they show up in audit logs and analytics queries
downstream; silently renaming one is a breaking change.
"""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError

import pytest

from brain.agent_identity import AgentBillOfMaterials, SessionSource


def test_session_source_has_expected_members():
    """The 8 enum members are all present and stable."""

    assert {s.value for s in SessionSource} == {
        "cli",
        "mcp",
        "web",
        "exec",
        "workflow",
        "subagent",
        "internal",
        "unknown",
    }


def test_session_source_default_is_unknown():
    """A new ABOM without an explicit source defaults to UNKNOWN."""

    abom = AgentBillOfMaterials(
        agent_version="1.0.0",
        agent_harness_id="sb-kernel-runtime/1",
        running_location="local",
    )
    assert abom.session_source is SessionSource.UNKNOWN


def test_abom_is_frozen():
    """ABOM is a frozen dataclass — mutation raises."""

    abom = AgentBillOfMaterials(
        agent_version="1.0.0",
        agent_harness_id="sb-kernel-runtime/1",
        running_location="local",
    )
    with pytest.raises(FrozenInstanceError):
        abom.agent_version = "2.0.0"  # type: ignore[misc]


def test_abom_is_hashable():
    """Frozen dataclass + hashable fields → ABOM can be put in a set."""

    a = AgentBillOfMaterials(
        agent_version="1.0.0",
        agent_harness_id="sb-kernel-runtime/1",
        running_location="local",
    )
    b = AgentBillOfMaterials(
        agent_version="1.0.0",
        agent_harness_id="sb-kernel-runtime/1",
        running_location="local",
    )
    assert {a, b} == {a}


def test_abom_to_dict_is_json_serializable():
    """to_dict produces a plain dict with stringified enum, JSON-encodable."""

    abom = AgentBillOfMaterials(
        agent_version="3.1.4",
        agent_harness_id="sb-kernel-runtime/22",
        running_location="vercel:fra1",
        session_source=SessionSource.WORKFLOW,
        host_fingerprint="sha256:abc",
    )
    data = abom.to_dict()
    assert data["session_source"] == "workflow"  # not the enum object
    assert data["host_fingerprint"] == "sha256:abc"
    # Round-trips through json with no custom encoder.
    encoded = json.dumps(data)
    assert json.loads(encoded) == data


def test_abom_from_dict_round_trips():
    """from_dict(to_dict(x)) == x for any valid ABOM."""

    original = AgentBillOfMaterials(
        agent_version="1.0.0",
        agent_harness_id="sb-kernel-runtime/22",
        running_location="local",
        session_source=SessionSource.MCP,
        host_fingerprint=None,
    )
    rehydrated = AgentBillOfMaterials.from_dict(original.to_dict())
    assert rehydrated == original


def test_abom_from_dict_unknown_source_falls_back_to_unknown():
    """A future / typo'd source string degrades gracefully to UNKNOWN."""

    abom = AgentBillOfMaterials.from_dict(
        {
            "agent_version": "1.0.0",
            "agent_harness_id": "sb-kernel-runtime/1",
            "running_location": "local",
            "session_source": "from_the_future",
        }
    )
    assert abom.session_source is SessionSource.UNKNOWN


def test_abom_host_fingerprint_defaults_to_none():
    """The fingerprint is opt-in — callers that don't supply one get None."""

    abom = AgentBillOfMaterials(
        agent_version="1.0.0",
        agent_harness_id="sb-kernel-runtime/1",
        running_location="local",
    )
    assert abom.host_fingerprint is None


def test_session_source_string_compatibility():
    """SessionSource is a StrEnum so it compares equal to its string value."""

    assert SessionSource.CLI == "cli"
    assert SessionSource("mcp") is SessionSource.MCP
