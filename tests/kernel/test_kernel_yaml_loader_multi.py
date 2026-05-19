"""Tests for the multi-agent YAML loader."""

from __future__ import annotations

import textwrap

import pytest

from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.agent_registry import AgentRegistry
from brain.kernel.yaml_loader import (
    AgentDefinitionLoadError,
    AgentGraph,
    load_agents_from_dict,
    load_agents_from_yaml,
)


# ---------------------------------------------------------------------------
# Single-agent path wraps into a graph
# ---------------------------------------------------------------------------


def test_single_agent_dict_wrapped_into_graph():
    graph = load_agents_from_dict({"name": "solo"})
    assert isinstance(graph, AgentGraph)
    assert graph.entry.name == "solo"
    assert graph.entry_name == "solo"
    assert isinstance(graph.registry, AgentRegistry)
    assert graph.registry.names() == ["solo"]


def test_single_agent_yaml_wrapped_into_graph(tmp_path):
    f = tmp_path / "solo.yaml"
    f.write_text("name: solo\ndescription: just me\n")
    graph = load_agents_from_yaml(f)
    assert graph.entry.name == "solo"
    assert graph.entry.description == "just me"


# ---------------------------------------------------------------------------
# Multi-agent path
# ---------------------------------------------------------------------------


def test_multi_agent_dict_loads_all_with_first_as_default_entry():
    graph = load_agents_from_dict(
        {
            "agents": [
                {"name": "triage"},
                {"name": "refunds"},
                {"name": "billing"},
            ]
        }
    )
    assert graph.entry_name == "triage"
    assert set(graph.registry.names()) == {"triage", "refunds", "billing"}


def test_multi_agent_explicit_entry_point():
    graph = load_agents_from_dict(
        {
            "agents": [{"name": "a"}, {"name": "b"}],
            "entry_point": "b",
        }
    )
    assert graph.entry.name == "b"


def test_unknown_entry_point_rejected():
    with pytest.raises(AgentDefinitionLoadError, match="entry_point 'ghost' not found"):
        load_agents_from_dict({"agents": [{"name": "a"}], "entry_point": "ghost"})


def test_non_string_entry_point_rejected():
    with pytest.raises(AgentDefinitionLoadError, match="entry_point must be a string"):
        load_agents_from_dict({"agents": [{"name": "a"}], "entry_point": 42})


def test_duplicate_agent_names_rejected():
    with pytest.raises(AgentDefinitionLoadError, match="duplicate agent name"):
        load_agents_from_dict({"agents": [{"name": "a"}, {"name": "a"}]})


def test_empty_agents_list_rejected():
    with pytest.raises(AgentDefinitionLoadError, match="non-empty list"):
        load_agents_from_dict({"agents": []})


def test_agents_must_be_list_not_dict():
    with pytest.raises(AgentDefinitionLoadError, match="non-empty list"):
        load_agents_from_dict({"agents": {"a": {}}})


def test_per_agent_entry_must_be_mapping():
    with pytest.raises(AgentDefinitionLoadError, match="agents\\[1\\] must be a mapping"):
        load_agents_from_dict({"agents": [{"name": "a"}, "not a mapping"]})


def test_unknown_top_level_key_rejected_strict():
    with pytest.raises(AgentDefinitionLoadError, match="unknown multi-agent config keys"):
        load_agents_from_dict({"agents": [{"name": "a"}], "bogus": 1})


def test_unknown_top_level_key_lenient_mode_passes():
    graph = load_agents_from_dict(
        {"agents": [{"name": "a"}], "bogus": 1},
        strict=False,
    )
    assert graph.entry.name == "a"


# ---------------------------------------------------------------------------
# Handoff cross-validation
# ---------------------------------------------------------------------------


def test_handoff_to_known_agent_passes():
    graph = load_agents_from_dict(
        {
            "agents": [
                {"name": "triage", "handoffs": [{"agent": "refunds"}]},
                {"name": "refunds"},
            ]
        }
    )
    triage = graph.registry["triage"]
    assert triage.handoffs[0].agent_name == "refunds"


def test_handoff_to_unknown_agent_rejected():
    with pytest.raises(AgentDefinitionLoadError, match="handoff to unknown agent 'ghost'"):
        load_agents_from_dict(
            {
                "agents": [
                    {"name": "triage", "handoffs": [{"agent": "ghost"}]},
                ]
            }
        )


# ---------------------------------------------------------------------------
# Metadata + file round-trip
# ---------------------------------------------------------------------------


def test_file_level_metadata_preserved():
    graph = load_agents_from_dict(
        {
            "agents": [{"name": "a"}],
            "metadata": {"team": "platform"},
        }
    )
    assert graph.metadata == {"team": "platform"}


def test_yaml_file_round_trip(tmp_path):
    f = tmp_path / "graph.yaml"
    f.write_text(
        textwrap.dedent(
            """
            schema_version: "1.0"
            agents:
              - name: triage
                description: routes the request
                handoffs:
                  - agent: refunds
                  - agent: billing
              - name: refunds
                description: handles refunds
              - name: billing
                description: handles billing
            entry_point: triage
            metadata:
              team: customer-service
            """
        )
    )
    graph = load_agents_from_yaml(f)
    assert graph.entry_name == "triage"
    assert set(graph.registry.names()) == {"triage", "refunds", "billing"}
    assert graph.metadata == {"team": "customer-service"}
    assert {h.agent_name for h in graph.entry.handoffs} == {"refunds", "billing"}


# ---------------------------------------------------------------------------
# graph.all() integration with Runner
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_runner_handoff_resolves_through_graph_registry():
    from brain.kernel.runner import ModelReply, ModelToolCall, Runner

    graph = load_agents_from_dict(
        {
            "agents": [
                {"name": "triage", "handoffs": [{"agent": "refunds"}]},
                {"name": "refunds"},
            ]
        }
    )

    seq = [
        ModelReply(
            tool_calls=[ModelToolCall(name="transfer_to_refunds", arguments={})],
            finish_reason="tool_calls",
        ),
        ModelReply(content="refund processed"),
    ]
    idx = {"n": 0}

    async def model(ctx, agent, items):
        i = idx["n"]
        idx["n"] = i + 1
        return seq[min(i, len(seq) - 1)]

    result = await Runner.run(
        graph.entry, "I want a refund", model_call_fn=model, agent_registry=graph.all()
    )
    assert result.final_output == "refund processed"
    assert result.last_agent == "refunds"


# ---------------------------------------------------------------------------
# AgentGraph helpers
# ---------------------------------------------------------------------------


def test_agent_graph_all_returns_dict():
    graph = load_agents_from_dict({"agents": [{"name": "a"}, {"name": "b"}]})
    mapping = graph.all()
    assert set(mapping.keys()) == {"a", "b"}
    assert all(isinstance(v, AgentDefinition) for v in mapping.values())


def test_agent_graph_entry_name_property():
    graph = load_agents_from_dict({"agents": [{"name": "x"}]})
    assert graph.entry_name == "x"
