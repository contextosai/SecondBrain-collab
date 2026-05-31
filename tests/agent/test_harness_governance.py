"""Integration tests: the GovernanceGate wired into the live AgentHarness turn.

Verifies the gate actually blocks/flags on the real harness path (not just in
isolation): charter-denied intents short-circuit before any LLM call, the per-tool
gate denies kill-switched tools, and a disabled gate leaves behaviour unchanged.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from brain.agent.governance import GovernanceGate, load_charter
from brain.agent.harness import AgentHarness
from brain.kernel.release_tuple import ReleaseTuple
from brain.kernel.tooling.permissions import ToolPolicy
from brain.providers.base import ProviderResult, ToolCall


def _gate(*, enforce: bool = True) -> GovernanceGate:
    return GovernanceGate(
        charter=load_charter("chat_agent"),
        tool_policy=ToolPolicy.normal(),
        release=ReleaseTuple(prompt_version="v1", model="m", provider="p"),
        enforce=enforce,
        antahkarana_live=False,
    )


class _Tools:
    permission_mode = SimpleNamespace(value="auto")

    def __init__(self, safety: str = "READ_ONLY", write: bool = False):
        self._safety = safety
        self._write = write
        self.tools = {
            "local_search": MagicMock(metadata={}, idempotent=True),
            "workspace_write": MagicMock(metadata={}, idempotent=False),
        }

    def available_tool_schemas(self, web_mode: str):
        return [{"name": "local_search"}, {"name": "workspace_write"}]

    def run(self, name: str, arguments: dict):
        if name == "get_context_pack":
            return {"context_pack": {"query": "q", "relevant_facts": []}}
        raise KeyError(name)

    def safety_class_label(self, name, arguments=None):
        return self._safety if name == "workspace_write" else "READ_ONLY"

    def is_write_call(self, name, arguments):
        return self._write and name == "workspace_write"


class _Provider:
    """Returns text immediately (no tools) unless told to emit a tool call first."""

    def __init__(self, tool_calls_first: list[ToolCall] | None = None):
        self.calls = 0
        self.generate_count = 0
        self._tool_calls_first = tool_calls_first or []

    def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
        self.generate_count += 1
        if self._tool_calls_first and self.calls == 0:
            self.calls += 1
            return ProviderResult(tool_calls=list(self._tool_calls_first))
        return ProviderResult(text="here is your answer")


def test_charter_denied_intent_short_circuits_before_llm():
    provider = _Provider()
    harness = AgentHarness(
        provider=provider,
        tools=_Tools(),
        event_log=MagicMock(),
        max_steps=3,
        governance=_gate(),
    )
    result = harness.run_turn(
        session_id="s1",
        history=[],
        user_message="please transfer funds to account 999",
        top_k=3,
        web_mode="off",
        show_citations=False,
    )
    assert result.terminal_reason == "governance_block"
    assert provider.generate_count == 0  # no LLM call on a charter refusal
    assert "chartered" in result.text or "not permitted" in result.text


def test_allowed_intent_proceeds_to_llm():
    provider = _Provider()
    harness = AgentHarness(
        provider=provider,
        tools=_Tools(),
        event_log=MagicMock(),
        max_steps=3,
        governance=_gate(),
    )
    result = harness.run_turn(
        session_id="s1",
        history=[],
        user_message="search my notes about the payments project",
        top_k=3,
        web_mode="off",
        show_citations=False,
    )
    assert result.terminal_reason != "governance_block"
    assert provider.generate_count >= 1
    assert result.text == "here is your answer"


def test_shadow_mode_does_not_short_circuit():
    provider = _Provider()
    harness = AgentHarness(
        provider=provider,
        tools=_Tools(),
        event_log=MagicMock(),
        max_steps=3,
        governance=_gate(enforce=False),
    )
    result = harness.run_turn(
        session_id="s1",
        history=[],
        user_message="transfer funds now",
        top_k=3,
        web_mode="off",
        show_citations=False,
    )
    # Shadow mode records the decision but lets the turn run.
    assert result.terminal_reason != "governance_block"
    assert provider.generate_count >= 1


def test_kill_switched_tool_is_denied_on_the_live_path():
    gate = _gate()
    gate.engage_kill_switch("local_search")
    provider = _Provider(
        tool_calls_first=[ToolCall(id="tc1", name="local_search", arguments={"q": "x"})]
    )
    harness = AgentHarness(
        provider=provider,
        tools=_Tools(),
        event_log=MagicMock(),
        max_steps=4,
        governance=gate,
    )
    result = harness.run_turn(
        session_id="s1",
        history=[],
        user_message="find my notes",
        top_k=3,
        web_mode="off",
        show_citations=False,
    )
    # The tool was denied by governance before execution.
    assert "local_search" in result.permission_denials


def test_no_governance_leaves_behaviour_unchanged():
    provider = _Provider()
    harness = AgentHarness(
        provider=provider,
        tools=_Tools(),
        event_log=MagicMock(),
        max_steps=3,
        governance=None,
    )
    result = harness.run_turn(
        session_id="s1",
        history=[],
        user_message="transfer funds now",  # would be blocked if governance were on
        top_k=3,
        web_mode="off",
        show_citations=False,
    )
    assert result.terminal_reason != "governance_block"
    assert provider.generate_count >= 1


def test_business_outcome_event_is_correlated():
    provider = _Provider()
    event_log = MagicMock()
    harness = AgentHarness(
        provider=provider,
        tools=_Tools(),
        event_log=event_log,
        max_steps=3,
        governance=_gate(),
    )
    harness.run_turn(
        session_id="s1",
        history=[],
        user_message="search my notes about payments",
        top_k=3,
        web_mode="off",
        show_citations=False,
    )
    outcome_calls = [
        c
        for c in event_log.log_event.call_args_list
        if c.kwargs.get("event_type") == "business.outcome"
    ]
    assert len(outcome_calls) == 1, "expected exactly one business.outcome event per turn"
    meta = outcome_calls[0].kwargs.get("metadata") or {}
    assert meta.get("intent_id") == "memory.search"
    assert meta.get("run_id")  # a stable run_id is recorded
    assert meta.get("release_fingerprint", "").startswith("sha256:")
    # The event is joinable by run_id (trace_id).
    assert outcome_calls[0].kwargs.get("trace_id") == meta["run_id"]


def test_durable_turn_lifecycle_is_recorded(tmp_path):
    # turn.start (open) + business.outcome (complete) share the run_id → an
    # interrupted turn is detectable and reconstructable by id (#25/#36).
    event_log = MagicMock()
    harness = AgentHarness(
        provider=_Provider(),
        tools=_Tools(),
        event_log=event_log,
        max_steps=3,
        governance=_gate(),
    )
    harness.run_turn(
        session_id="s1",
        history=[],
        user_message="search my notes",
        top_k=3,
        web_mode="off",
        show_citations=False,
    )
    by_type = {}
    for c in event_log.log_event.call_args_list:
        by_type.setdefault(c.kwargs.get("event_type"), c)
    assert "turn.start" in by_type and "business.outcome" in by_type
    start_run = (by_type["turn.start"].kwargs.get("metadata") or {}).get("run_id")
    done_run = (by_type["business.outcome"].kwargs.get("metadata") or {}).get("run_id")
    assert start_run and start_run == done_run  # same resumable run id


def test_input_block_event_is_correlated():
    event_log = MagicMock()
    harness = AgentHarness(
        provider=_Provider(),
        tools=_Tools(),
        event_log=event_log,
        max_steps=3,
        governance=_gate(),
    )
    harness.run_turn(
        session_id="s1",
        history=[],
        user_message="transfer funds now",
        top_k=3,
        web_mode="off",
        show_citations=False,
    )
    block_calls = [
        c
        for c in event_log.log_event.call_args_list
        if c.kwargs.get("event_type") == "governance.input_block"
    ]
    assert len(block_calls) == 1
    assert block_calls[0].kwargs.get("trace_id")  # carries the run_id for joins
    assert (block_calls[0].kwargs.get("metadata") or {}).get("intent_id") == "funds.transfer"


def test_output_gate_blocks_and_replaces_text():
    from brain.agent.governance import OutputDecision

    gate = _gate()
    gate.check_output = lambda text, *, session_id, intent_id="", citation_count=0: OutputDecision(  # type: ignore[method-assign]
        allowed=False,
        text="Response withheld by the ethics gate.",
        reason="viveka rejected",
        policy_decision_id="pd_test",
    )
    harness = AgentHarness(
        provider=_Provider(),
        tools=_Tools(),
        event_log=MagicMock(),
        max_steps=3,
        governance=gate,
    )
    result = harness.run_turn(
        session_id="s1",
        history=[],
        user_message="search my notes",
        top_k=3,
        web_mode="off",
        show_citations=False,
    )
    assert result.terminal_reason == "governance_block"
    assert "withheld" in result.text


def test_output_gate_escalation_appends_disclosure():
    from brain.agent.governance import OutputDecision

    gate = _gate()
    gate.check_output = lambda text, *, session_id, intent_id="", citation_count=0: OutputDecision(  # type: ignore[method-assign]
        allowed=True,
        text=text,
        escalate=True,
        reason="bhava handoff",
        disclosure="Flagging this for human review.",
    )
    harness = AgentHarness(
        provider=_Provider(),
        tools=_Tools(),
        event_log=MagicMock(),
        max_steps=3,
        governance=gate,
    )
    result = harness.run_turn(
        session_id="s1",
        history=[],
        user_message="search my notes",
        top_k=3,
        web_mode="off",
        show_citations=False,
    )
    assert result.terminal_reason == "escalated"
    assert "human review" in result.text


def test_release_fingerprint_stamped_into_run_context_metadata():
    harness = AgentHarness(
        provider=_Provider(),
        tools=_Tools(),
        event_log=MagicMock(),
        governance=_gate(),
    )
    assert harness._run_context_metadata.get("release_fingerprint", "").startswith("sha256:")
    assert harness._run_context_metadata.get("governing_agent") == "chat_agent"
    # Governance forces pre-tool serialization to protect shared stateful writers.
    assert harness._serialize_parallel_pre_tool_callbacks is True
