"""Kernel agent prompt lane metadata and registry wiring tests."""

from __future__ import annotations


import pytest


class _NullLedger:
    def record(self, entry):
        pass


def test_karma_entry_metadata_field_exists_and_round_trips():
    from brain.antahkarana.karma.models import KarmaEntry

    entry = KarmaEntry(
        action_id="a1",
        action_type="query",
        metadata={"kernel_agent_yaml_path": "/tmp/agent.yaml", "kernel_agent_name": "researcher"},
    )
    assert entry.metadata["kernel_agent_yaml_path"] == "/tmp/agent.yaml"
    assert entry.metadata["kernel_agent_name"] == "researcher"


def test_karma_entry_metadata_defaults_to_empty_dict():
    """Backwards-compat: existing constructors (no metadata kwarg) keep working."""
    from brain.antahkarana.karma.models import KarmaEntry

    entry = KarmaEntry(action_id="a1", action_type="query")
    assert entry.metadata == {}


@pytest.mark.asyncio
async def test_karma_recording_hooks_stamps_yaml_path_on_query_entry():
    from brain.antahkarana.karma.models import KarmaEntry
    from brain.kernel.karma_session import KarmaRecordingHooks
    from brain.kernel.run_context import RunContext

    captured: list[KarmaEntry] = []

    class _Ledger:
        def record(self, entry):
            captured.append(entry)

    hooks = KarmaRecordingHooks(_Ledger(), agent_yaml_path="/some/agent.yaml")
    ctx = RunContext(agent_name="researcher")
    ctx.metadata["initial_prompt"] = "what time is the meeting?"
    await hooks.on_run_end(ctx, "researcher", None)  # output=None → regret

    assert len(captured) == 1
    entry = captured[0]
    assert entry.action_type == "query"
    assert entry.regret is True
    assert entry.metadata["kernel_agent_yaml_path"] == "/some/agent.yaml"
    assert entry.metadata["kernel_agent_name"] == "researcher"


@pytest.mark.asyncio
async def test_karma_recording_hooks_stamps_tool_name_on_tool_entry():
    from brain.antahkarana.karma.models import KarmaEntry
    from brain.kernel.karma_session import KarmaRecordingHooks
    from brain.kernel.run_context import RunContext

    captured: list[KarmaEntry] = []

    class _Ledger:
        def record(self, entry):
            captured.append(entry)

    hooks = KarmaRecordingHooks(_Ledger(), agent_yaml_path="/x.yaml")
    ctx = RunContext(agent_name="a")
    await hooks.on_tool_start(ctx, "a", "vault_search", {"q": "hi"}, "c1")
    await hooks.on_tool_end(ctx, "a", "vault_search", None, "c1")  # None → no_result

    assert len(captured) == 1
    entry = captured[0]
    assert entry.action_type == "tool_call"
    assert entry.metadata["kernel_agent_yaml_path"] == "/x.yaml"
    assert entry.metadata["kernel_agent_name"] == "a"
    assert entry.metadata["kernel_tool_name"] == "vault_search"


def test_karma_recording_hooks_without_yaml_path_omits_key():
    """No path means no kernel_agent_yaml_path key — the bridge skips."""
    from brain.kernel.karma_session import KarmaRecordingHooks

    hooks = KarmaRecordingHooks(_NullLedger())
    md = hooks._build_metadata(agent_name="a")
    assert "kernel_agent_yaml_path" not in md
    assert md.get("kernel_agent_name") == "a"


def test_kernel_query_action_routes_to_kernel_agent_prompt():
    from brain.autotune.karma_bridge import lane_for_action_type

    assert lane_for_action_type("query") == "kernel_agent_prompt"
    assert lane_for_action_type("tool_call") == "kernel_agent_prompt"


def test_kernel_agent_prompt_lane_spec_loads():
    from brain.autotune.registry import LaneRegistry

    reg = LaneRegistry()
    spec = reg.get("kernel_agent_prompt")
    assert spec.name == "kernel_agent_prompt"
    assert spec.kind == "prompt"
    assert spec.evaluator == "kernel.agent_eval"
    # Patterns should target kernel YAML locations.
    assert any("kernel" in p or "agents" in p for p in spec.mutable_paths)


def test_kernel_agent_prompt_lane_resolves_evaluator():
    from brain.autotune.evaluators.kernel_agent import KernelAgentEvaluator
    from brain.autotune.registry import LaneRegistry

    reg = LaneRegistry()
    spec = reg.get("kernel_agent_prompt")
    ev = reg.evaluator_for(spec)
    assert isinstance(ev, KernelAgentEvaluator)


def test_kernel_agent_prompt_lane_resolves_mutation_strategy():
    """Runner's lane-name dispatch picks the kernel mutator, not PromptMutationStrategy."""
    from brain.autotune.kernel_agent_mutations import KernelAgentPromptMutationStrategy
    from brain.autotune.registry import LaneRegistry
    from brain.autotune.runner import _mutation_strategy

    reg = LaneRegistry()
    spec = reg.get("kernel_agent_prompt")
    strategy = _mutation_strategy(spec)
    assert isinstance(strategy, KernelAgentPromptMutationStrategy)


def test_kernel_agent_prompt_is_a_known_spec():
    """Per the existing bridge test, every KARMA_ACTION_TO_LANE value
    must resolve to a real spec. With `kernel_agent_prompt` now mapped,
    it must also be a registered lane file."""
    from brain.autotune.registry import LaneRegistry

    names = {s.name for s in LaneRegistry().list()}
    assert "kernel_agent_prompt" in names
