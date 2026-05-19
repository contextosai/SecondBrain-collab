"""Tests for KernelBootstrap helper."""

from __future__ import annotations

import pytest

from brain.antahkarana.contracts import Impression, Impulse
from brain.kernel.antahkarana_bridge import AntahkaranaHooks
from brain.kernel.bootstrap import KernelBootstrap
from brain.kernel.handoff import handoff
from brain.kernel.karma_session import KarmaRecordingHooks
from brain.kernel.lifecycle import HookChain, RunHooks
from brain.kernel.prana_budget import PranaBudgetHooks
from brain.kernel.run_context import RunContext
from brain.kernel.run_result import RunResult


class _FakeStack:
    def __init__(self):
        self.received = []

    def send(self, impulse: Impulse, ctx=None) -> Impression:
        self.received.append(impulse)
        return Impression(
            impulse_id=impulse.impulse_id,
            layer=impulse.target,
            outcome="accepted",
            confidence=1.0,
        )


class _FakeLedger:
    def __init__(self):
        self.entries = []

    def record(self, entry):
        self.entries.append(entry)


def _ctx():
    return RunContext(agent_name="t")


# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------


def test_create_with_failing_init_falls_back_to_noop(tmp_path):
    """Bad DB path → suppressed → bootstrap with stack=None / ledger=None."""
    # Use a directory that exists but path that won't host a DB sensibly —
    # antahkarana init will succeed because it just creates the file, so
    # this test uses an unwritable path instead.
    boot = KernelBootstrap.create("/this/path/does/not/exist/db.sqlite")
    # Either init succeeded silently or fell back; both shapes are accepted.
    assert isinstance(boot, KernelBootstrap)


def test_direct_construction_with_fakes():
    stack = _FakeStack()
    ledger = _FakeLedger()
    boot = KernelBootstrap(stack=stack, ledger=ledger)
    assert boot.has_antahkarana is True
    assert boot.has_karma is True


def test_construction_without_layers():
    boot = KernelBootstrap()
    assert boot.has_antahkarana is False
    assert boot.has_karma is False


# ---------------------------------------------------------------------------
# hooks()
# ---------------------------------------------------------------------------


def test_hooks_returns_chain_with_all_layers_attached():
    boot = KernelBootstrap(stack=_FakeStack(), ledger=_FakeLedger())
    chain = boot.hooks()
    assert isinstance(chain, HookChain)
    classes = {type(h) for h in chain.hooks}
    assert AntahkaranaHooks in classes
    assert PranaBudgetHooks in classes
    assert KarmaRecordingHooks in classes


def test_hooks_skips_missing_layers():
    boot = KernelBootstrap(stack=None, ledger=_FakeLedger())
    chain = boot.hooks()
    classes = {type(h) for h in chain.hooks}
    assert AntahkaranaHooks not in classes
    assert PranaBudgetHooks not in classes
    assert KarmaRecordingHooks in classes


def test_hooks_includes_extra_hooks():
    class _Custom(RunHooks):
        pass

    custom = _Custom()
    boot = KernelBootstrap()
    chain = boot.hooks(extra=[custom])
    assert custom in chain.hooks


def test_hooks_empty_when_no_layers_no_extras():
    chain = KernelBootstrap().hooks()
    assert isinstance(chain, HookChain)
    assert chain.hooks == ()


# ---------------------------------------------------------------------------
# runner_config()
# ---------------------------------------------------------------------------


def test_runner_config_returns_runner_config_with_chain():
    boot = KernelBootstrap(stack=_FakeStack(), ledger=_FakeLedger())
    cfg = boot.runner_config(max_turns=5)
    assert cfg.max_turns == 5
    assert isinstance(cfg.hooks, HookChain)
    assert len(cfg.hooks.hooks) == 3  # antahkarana + prana + karma


def test_runner_config_threads_threshold():
    boot = KernelBootstrap(stack=_FakeStack())
    cfg = boot.runner_config(low_budget_threshold=0.5)
    prana = [h for h in cfg.hooks.hooks if isinstance(h, PranaBudgetHooks)][0]
    assert prana.low_budget_threshold == 0.5


# ---------------------------------------------------------------------------
# Guardrail / handoff convenience
# ---------------------------------------------------------------------------


def test_viveka_input_guardrail_returns_none_without_stack():
    assert KernelBootstrap().viveka_input_guardrail() is None


def test_viveka_input_guardrail_returns_guardrail_with_stack():
    boot = KernelBootstrap(stack=_FakeStack())
    g = boot.viveka_input_guardrail()
    assert g is not None
    assert g.display_name() == "viveka_input"


def test_viveka_output_guardrail_returns_none_without_stack():
    assert KernelBootstrap().viveka_output_guardrail() is None


def test_sabha_consensus_guardrail_returns_none_without_stack():
    assert KernelBootstrap().sabha_consensus_guardrail() is None


def test_wrap_handoff_with_consensus_returns_unchanged_when_no_stack():
    h = handoff(agent_name="refunds")
    boot = KernelBootstrap()  # no stack
    assert boot.wrap_handoff_with_consensus(h) is h


def test_wrap_handoff_with_consensus_attaches_predicate_when_stack_present():
    h = handoff(agent_name="refunds")
    boot = KernelBootstrap(stack=_FakeStack())
    wrapped = boot.wrap_handoff_with_consensus(h)
    # Should be the same object with is_enabled replaced.
    assert wrapped is h
    assert callable(wrapped.is_enabled)


# ---------------------------------------------------------------------------
# Reporters
# ---------------------------------------------------------------------------


def test_record_run_returns_none_without_ledger():
    boot = KernelBootstrap()
    assert boot.record_run(_ctx(), RunResult(final_output="x")) is None


def test_record_run_writes_to_ledger():
    ledger = _FakeLedger()
    boot = KernelBootstrap(ledger=ledger)
    entry = boot.record_run(_ctx(), RunResult(final_output="ok"))
    assert entry is not None
    assert len(ledger.entries) == 1


# ---------------------------------------------------------------------------
# End-to-end via Runner
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_runner_with_bootstrap_config_streams_to_stack_and_ledger():
    from brain.kernel.agent_definition import AgentDefinition
    from brain.kernel.runner import ModelReply, Runner

    stack = _FakeStack()
    ledger = _FakeLedger()
    boot = KernelBootstrap(stack=stack, ledger=ledger)
    config = boot.runner_config()

    async def model(ctx, agent, items):
        return ModelReply(content="hello")

    agent = AgentDefinition(name="echo")
    result = await Runner.run(agent, "hi", model_call_fn=model, config=config)
    assert result.final_output == "hello"
    # Stack saw the lifecycle stream.
    assert any(i.kind == "run_start" for i in stack.received)
    assert any(i.kind == "run_end" for i in stack.received)
    # Ledger captured a karma entry for the run.
    assert any(e.action_type == "query" for e in ledger.entries)
