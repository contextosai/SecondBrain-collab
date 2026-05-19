"""Tests for the YAML loader."""

from __future__ import annotations

import sys
import textwrap
import types

import pytest

from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.contracts import SafetyClass, ToolArgSchema, ToolSpec
from brain.kernel.tool import FunctionTool
from brain.kernel.tooling import ToolPolicy
from brain.kernel.tooling.executor import ToolExecutor
from brain.kernel.tooling.registry import ToolRegistry
from brain.kernel.yaml_loader import (
    AgentDefinitionLoadError,
    load_agent_from_dict,
    load_agent_from_yaml,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_registry_with_search():
    registry = ToolRegistry()
    spec = ToolSpec(
        tool_id="vault.search",
        name="Vault Search",
        description="Search the vault",
        safety_class=SafetyClass.READ_ONLY,
        args_schema=[
            ToolArgSchema(name="query", type="string", required=True),
        ],
    )
    registry.register(spec, lambda *, query: {"hits": [query]})
    executor = ToolExecutor(registry, policy=ToolPolicy.normal())
    return registry, executor


# ---------------------------------------------------------------------------
# Basic shape
# ---------------------------------------------------------------------------


def test_minimal_definition_loads():
    agent = load_agent_from_dict({"name": "echo"})
    assert isinstance(agent, AgentDefinition)
    assert agent.name == "echo"
    assert agent.tools == []
    assert agent.handoffs == []


def test_missing_name_rejected():
    with pytest.raises(AgentDefinitionLoadError, match="requires a `name`"):
        load_agent_from_dict({})


def test_unknown_key_rejected_strict():
    with pytest.raises(AgentDefinitionLoadError, match="unknown agent config keys"):
        load_agent_from_dict({"name": "x", "bogus": 1})


def test_unknown_key_warns_in_lenient_mode():
    agent = load_agent_from_dict({"name": "x", "bogus": 1}, strict=False)
    assert agent.name == "x"


# ---------------------------------------------------------------------------
# Model settings
# ---------------------------------------------------------------------------


def test_model_settings_round_trip():
    agent = load_agent_from_dict(
        {
            "name": "a",
            "model_settings": {"temperature": 0.7, "max_tokens": 1000},
        }
    )
    assert agent.model_settings.temperature == 0.7
    assert agent.model_settings.max_tokens == 1000


def test_model_settings_must_be_mapping():
    with pytest.raises(AgentDefinitionLoadError, match="must be a mapping"):
        load_agent_from_dict({"name": "a", "model_settings": ["bad"]})


# ---------------------------------------------------------------------------
# Tools — registry kind
# ---------------------------------------------------------------------------


def test_registry_tool_resolves():
    registry, executor = _make_registry_with_search()
    agent = load_agent_from_dict(
        {
            "name": "research",
            "tools": [{"kind": "registry", "tool_id": "vault.search"}],
        },
        tool_registry=registry,
        executor=executor,
    )
    assert len(agent.tools) == 1
    assert agent.tools[0].name == "vault.search"


def test_registry_tool_missing_registry_rejected():
    with pytest.raises(AgentDefinitionLoadError, match="requires both"):
        load_agent_from_dict(
            {
                "name": "a",
                "tools": [{"kind": "registry", "tool_id": "x"}],
            }
        )


def test_registry_tool_unknown_id_rejected():
    registry, executor = _make_registry_with_search()
    with pytest.raises(AgentDefinitionLoadError, match="not registered"):
        load_agent_from_dict(
            {"name": "a", "tools": [{"kind": "registry", "tool_id": "missing"}]},
            tool_registry=registry,
            executor=executor,
        )


# ---------------------------------------------------------------------------
# Tools — function kind
# ---------------------------------------------------------------------------


def test_function_tool_imports_and_wraps(monkeypatch):
    module = types.ModuleType("fake_kernel_yaml_test_module")

    def echo(text: str) -> str:
        """Echo input."""
        return text

    module.echo = echo
    monkeypatch.setitem(sys.modules, "fake_kernel_yaml_test_module", module)

    agent = load_agent_from_dict(
        {
            "name": "a",
            "tools": [
                {"kind": "function", "module": "fake_kernel_yaml_test_module", "name": "echo"}
            ],
        }
    )
    assert len(agent.tools) == 1
    t = agent.tools[0]
    assert isinstance(t, FunctionTool)
    assert t.name == "echo"


def test_function_tool_missing_module_rejected():
    with pytest.raises(AgentDefinitionLoadError, match="cannot import module"):
        load_agent_from_dict(
            {
                "name": "a",
                "tools": [
                    {
                        "kind": "function",
                        "module": "definitely.not.a.real.module",
                        "name": "x",
                    }
                ],
            }
        )


def test_function_tool_missing_attr_rejected(monkeypatch):
    module = types.ModuleType("fake_yaml_attr_module")
    monkeypatch.setitem(sys.modules, "fake_yaml_attr_module", module)
    with pytest.raises(AgentDefinitionLoadError, match="has no attribute"):
        load_agent_from_dict(
            {
                "name": "a",
                "tools": [
                    {"kind": "function", "module": "fake_yaml_attr_module", "name": "missing"}
                ],
            }
        )


def test_function_tool_non_callable_rejected(monkeypatch):
    module = types.ModuleType("fake_yaml_noncallable")
    module.value = 42
    monkeypatch.setitem(sys.modules, "fake_yaml_noncallable", module)
    with pytest.raises(AgentDefinitionLoadError, match="expected callable"):
        load_agent_from_dict(
            {
                "name": "a",
                "tools": [{"kind": "function", "module": "fake_yaml_noncallable", "name": "value"}],
            }
        )


def test_pre_wrapped_function_tool_passed_through(monkeypatch):
    from brain.kernel.tool import tool

    @tool
    def already_wrapped(x: int) -> int:
        """Doubles x."""
        return x * 2

    module = types.ModuleType("fake_yaml_prewrapped")
    module.already_wrapped = already_wrapped
    monkeypatch.setitem(sys.modules, "fake_yaml_prewrapped", module)

    agent = load_agent_from_dict(
        {
            "name": "a",
            "tools": [
                {
                    "kind": "function",
                    "module": "fake_yaml_prewrapped",
                    "name": "already_wrapped",
                }
            ],
        }
    )
    assert agent.tools[0] is already_wrapped


def test_tools_must_be_list():
    with pytest.raises(AgentDefinitionLoadError, match="tools must be a list"):
        load_agent_from_dict({"name": "a", "tools": "not a list"})


def test_unknown_tool_kind_rejected():
    with pytest.raises(AgentDefinitionLoadError, match="must be one of"):
        load_agent_from_dict({"name": "a", "tools": [{"kind": "bogus", "tool_id": "x"}]})


# ---------------------------------------------------------------------------
# Handoffs
# ---------------------------------------------------------------------------


def test_handoff_basic():
    agent = load_agent_from_dict(
        {
            "name": "triage",
            "handoffs": [
                {"agent": "writer", "description": "Hand to writer."},
            ],
        }
    )
    assert len(agent.handoffs) == 1
    h = agent.handoffs[0]
    assert h.agent_name == "writer"
    assert h.description == "Hand to writer."


def test_handoff_tool_name_override():
    agent = load_agent_from_dict(
        {
            "name": "triage",
            "handoffs": [{"agent": "billing", "tool_name_override": "escalate_bill"}],
        }
    )
    assert agent.handoffs[0].tool_name == "escalate_bill"


def test_handoff_missing_agent_rejected():
    with pytest.raises(AgentDefinitionLoadError, match="agent is required"):
        load_agent_from_dict({"name": "a", "handoffs": [{"description": "x"}]})


# ---------------------------------------------------------------------------
# Guardrails
# ---------------------------------------------------------------------------


def test_viveka_input_guardrail_requires_stack():
    with pytest.raises(AgentDefinitionLoadError, match="requires `stack`"):
        load_agent_from_dict({"name": "a", "input_guardrails": [{"kind": "viveka"}]})


def test_viveka_input_guardrail_with_stack_attached():
    from brain.antahkarana.contracts import Impression, Impulse

    class _FakeStack:
        def send(self, impulse: Impulse, ctx=None) -> Impression:
            return Impression(
                impulse_id=impulse.impulse_id,
                layer=impulse.target,
                outcome="accepted",
                confidence=1.0,
            )

    agent = load_agent_from_dict(
        {"name": "a", "input_guardrails": [{"kind": "viveka"}]},
        stack=_FakeStack(),
    )
    assert len(agent.input_guardrails) == 1


def test_viveka_output_guardrail_with_stack():
    from brain.antahkarana.contracts import Impression, Impulse

    class _FakeStack:
        def send(self, impulse: Impulse, ctx=None) -> Impression:
            return Impression(
                impulse_id=impulse.impulse_id, layer=impulse.target, outcome="accepted"
            )

    agent = load_agent_from_dict(
        {"name": "a", "output_guardrails": [{"kind": "viveka"}]},
        stack=_FakeStack(),
    )
    assert len(agent.output_guardrails) == 1


def test_unknown_guardrail_kind_rejected():
    with pytest.raises(AgentDefinitionLoadError, match="must be one of"):
        load_agent_from_dict({"name": "a", "input_guardrails": [{"kind": "bogus"}]})


# ---------------------------------------------------------------------------
# YAML file loading
# ---------------------------------------------------------------------------


def test_yaml_file_round_trip(tmp_path):
    f = tmp_path / "agent.yaml"
    f.write_text(
        textwrap.dedent(
            """
            name: file_agent
            description: from file
            instructions: |
              You help with tests.
            model: claude-haiku-4-5
            model_settings:
              temperature: 0.3
            metadata:
              source: yaml
            """
        )
    )
    agent = load_agent_from_yaml(f)
    assert agent.name == "file_agent"
    assert agent.description == "from file"
    assert agent.model == "claude-haiku-4-5"
    assert agent.model_settings.temperature == 0.3
    assert agent.metadata == {"source": "yaml"}


def test_yaml_inline_string():
    text = "name: inline\ndescription: from string\n"
    agent = load_agent_from_yaml(text)
    assert agent.name == "inline"
    assert agent.description == "from string"


def test_yaml_invalid_parse_error(tmp_path):
    f = tmp_path / "bad.yaml"
    f.write_text("name: x\n  bad: indent: thing\n: oops:\n")
    with pytest.raises(AgentDefinitionLoadError, match="YAML parse error"):
        load_agent_from_yaml(f)


def test_yaml_must_be_mapping(tmp_path):
    f = tmp_path / "list.yaml"
    f.write_text("- not\n- a\n- mapping\n")
    with pytest.raises(AgentDefinitionLoadError, match="must decode to a mapping"):
        load_agent_from_yaml(f)


# ---------------------------------------------------------------------------
# Metadata + description
# ---------------------------------------------------------------------------


def test_metadata_preserved():
    agent = load_agent_from_dict({"name": "a", "metadata": {"team": "x", "version": 2}})
    assert agent.metadata == {"team": "x", "version": 2}


def test_instructions_string_pass_through():
    agent = load_agent_from_dict({"name": "a", "instructions": "be brief"})
    assert agent.instructions == "be brief"
