"""Comprehensive tests for the production-grade agent harness refactor.

Covers:
  - TurnBudget: deadline, step/tool/reflection claims, snapshot
  - DeadlineToken: expiry, cancel, from_budget
  - TurnRuntimeState: trace lifecycle, late-write gate, citations, repair counts
  - ToolOutcomes: typed outcomes, outcome_to_model_content, helpers
  - ArtifactStore: store/retrieve, TTL expiry, session cleanup
  - ReplayControl: idempotent dedup, non-idempotent always-allowed, retry on failure
  - ToolScheduler: READ_ONLY parallel, LOCAL_WRITE always sequential, resource overlap
  - TurnPreparer: per-turn hash, provider/model inference, message assembly
  - BoundedToolExecutor: deadline gate, late-write suppression, artifact offload
  - ReflectionEngine: budget-aware, deadline-aware, stub on exhaustion
  - TurnFinalizer: citation append, callbacks, decision record, no raises
"""

from __future__ import annotations

import time
from typing import Any
from unittest.mock import MagicMock

import pytest

pytestmark = [pytest.mark.slow]


# ---------------------------------------------------------------------------
# TurnBudget + DeadlineToken
# ---------------------------------------------------------------------------


class TestTurnBudget:
    def test_create_sets_future_deadline(self):
        from brain.agent.turn_budget import TurnBudget

        b = TurnBudget.create(timeout_s=60)
        assert b.remaining_s() > 55
        assert not b.is_expired()

    def test_expired_when_deadline_past(self):
        from brain.agent.turn_budget import TurnBudget

        b = TurnBudget.create(timeout_s=-1)
        assert b.is_expired()
        assert b.remaining_s() == 0.0

    def test_claim_step_exhaustion(self):
        from brain.agent.turn_budget import TurnBudget

        b = TurnBudget.create(timeout_s=60, max_steps=2)
        assert b.claim_step() is True
        assert b.claim_step() is True
        assert b.claim_step() is False  # exhausted

    def test_claim_tool_call_exhaustion(self):
        from brain.agent.turn_budget import TurnBudget

        b = TurnBudget.create(timeout_s=60, max_tool_calls=1)
        assert b.claim_tool_call() is True
        assert b.claim_tool_call() is False

    def test_claim_reflection_exhaustion(self):
        from brain.agent.turn_budget import TurnBudget

        b = TurnBudget.create(timeout_s=60, max_reflections=1)
        assert b.claim_reflection() is True
        assert b.claim_reflection() is False

    def test_per_tool_remaining_s_capped(self):
        from brain.agent.turn_budget import TurnBudget

        b = TurnBudget.create(timeout_s=60)
        result = b.per_tool_remaining_s(cap_s=10)
        assert result <= 10

    def test_per_tool_remaining_s_floor(self):
        from brain.agent.turn_budget import TurnBudget

        # Very short remaining → still floored at 5s
        b = TurnBudget.create(timeout_s=3)
        assert b.per_tool_remaining_s(cap_s=60) >= 3

    def test_snapshot_keys(self):
        from brain.agent.turn_budget import TurnBudget

        b = TurnBudget.create(timeout_s=60, max_steps=5)
        snap = b.snapshot()
        assert "remaining_s" in snap
        assert "steps_used" in snap
        assert "expired" in snap

    def test_tool_deadline_bounded(self):
        from brain.agent.turn_budget import TurnBudget

        b = TurnBudget.create(timeout_s=60)
        td = b.tool_deadline(cap_s=10)
        # tool_deadline must not exceed turn deadline
        assert td <= b.deadline
        # and should be close to now+10
        assert td <= time.perf_counter() + 11


class TestDeadlineToken:
    def test_not_expired_initially(self):
        from brain.agent.turn_budget import DeadlineToken

        tok = DeadlineToken(deadline=time.perf_counter() + 60)
        assert not tok.is_expired()
        assert tok.remaining_s() > 0

    def test_expired_when_past(self):
        from brain.agent.turn_budget import DeadlineToken

        tok = DeadlineToken(deadline=time.perf_counter() - 1)
        assert tok.is_expired()
        assert tok.remaining_s() == 0.0

    def test_cancel_marks_expired(self):
        from brain.agent.turn_budget import DeadlineToken

        tok = DeadlineToken(deadline=time.perf_counter() + 60)
        assert not tok.is_expired()
        tok.cancel()
        assert tok.is_expired()
        assert tok.remaining_s() == 0.0

    def test_from_budget(self):
        from brain.agent.turn_budget import DeadlineToken, TurnBudget

        b = TurnBudget.create(timeout_s=60)
        tok = DeadlineToken.from_budget(b, cap_s=5)
        # should expire in ≤ 5s, not 60s
        assert tok.remaining_s() <= 6


# ---------------------------------------------------------------------------
# TurnRuntimeState
# ---------------------------------------------------------------------------


class TestTurnRuntimeState:
    def _make_state(self, timeout_s: float = 60):
        from brain.agent.turn_budget import TurnBudget
        from brain.agent.turn_state import TurnRuntimeState

        return TurnRuntimeState(
            session_id="sess-test",
            budget=TurnBudget.create(timeout_s=timeout_s),
        )

    def test_write_gate_open_initially(self):
        state = self._make_state()
        assert state.is_accepting_writes() is True

    def test_close_writes(self):
        state = self._make_state()
        state.close_writes()
        assert state.is_accepting_writes() is False

    def test_trace_lifecycle_normal(self):
        state = self._make_state()
        state.set_trace_running("t1", "my_tool")
        ok = state.complete_trace("t1", latency_ms=100)
        assert ok is True
        assert state.tool_trace["t1"].status == "completed"

    def test_trace_late_arrival_suppressed(self):
        state = self._make_state()
        state.set_trace_running("t2", "slow_tool")
        state.mark_trace_timed_out("t2")
        # Late arrival
        ok = state.complete_trace("t2", latency_ms=5000)
        assert ok is False
        assert state.tool_trace["t2"].status == "timed_out_late"

    def test_complete_trace_no_entry_allows(self):
        state = self._make_state()
        # No trace registered → allow (conservative)
        ok = state.complete_trace("unregistered", latency_ms=0)
        assert ok is True

    def test_record_tool_result(self):
        state = self._make_state()
        state.record_tool_result(
            "web_search", status="ok", latency_ms=200, trace_id="t3", retryable=True
        )
        assert len(state.tool_results) == 1
        assert state.tool_results[0]["tool_name"] == "web_search"

    def test_increment_repair(self):
        state = self._make_state()
        assert state.increment_repair("call-1") == 1
        assert state.increment_repair("call-1") == 2
        assert state.repair_count("call-1") == 2
        assert state.repair_count("unknown") == 0

    def test_add_tokens(self):
        state = self._make_state()
        state.add_tokens(input_tokens=100, output_tokens=50)
        state.add_tokens(input_tokens=10, cache_read_tokens=5)
        assert state.input_tokens == 110
        assert state.output_tokens == 50
        assert state.cache_read_tokens == 5


# ---------------------------------------------------------------------------
# ToolOutcomes
# ---------------------------------------------------------------------------


class TestToolOutcomes:
    def test_execution_result_model_content(self):
        import json

        from brain.agent.tool_outcomes import ToolExecutionResult, outcome_to_model_content

        r = ToolExecutionResult(call_id="c1", tool_name="search", output={"x": 1}, elapsed_ms=100)
        content = outcome_to_model_content(r)
        parsed = json.loads(content)
        assert parsed["x"] == 1

    def test_timeout_model_content(self):
        import json

        from brain.agent.tool_outcomes import ToolTimeout, outcome_to_model_content

        t = ToolTimeout(
            call_id="c2", tool_name="slow", deadline_s=5.0, elapsed_ms=5100, retryable=True
        )
        content = json.loads(outcome_to_model_content(t))
        assert content["timed_out"] is True
        assert content["retryable"] is True

    def test_failure_model_content(self):
        import json

        from brain.agent.tool_outcomes import ToolFailure, outcome_to_model_content

        f = ToolFailure(
            call_id="c3", tool_name="boom", error="oops", retryable=False, elapsed_ms=50
        )
        content = json.loads(outcome_to_model_content(f))
        assert "oops" in content.get("error", "")

    def test_denied_model_content(self):
        import json

        from brain.agent.tool_outcomes import ToolDenied, outcome_to_model_content

        d = ToolDenied(call_id="c4", tool_name="rm", reason="deadline", details="expired")
        content = json.loads(outcome_to_model_content(d))
        assert content.get("denied") or "deadline" in str(content)

    def test_outcome_is_error(self):
        from brain.agent.tool_outcomes import (
            ToolDenied,
            ToolExecutionResult,
            ToolFailure,
            ToolTimeout,
            outcome_is_error,
        )

        assert (
            outcome_is_error(
                ToolExecutionResult(call_id="x", tool_name="t", output={}, elapsed_ms=0)
            )
            is False
        )
        assert (
            outcome_is_error(
                ToolTimeout(call_id="x", tool_name="t", deadline_s=0, elapsed_ms=0, retryable=True)
            )
            is True
        )
        assert (
            outcome_is_error(
                ToolFailure(call_id="x", tool_name="t", error="e", retryable=True, elapsed_ms=0)
            )
            is True
        )
        # ToolDenied is NOT classified as an error (it's a control-flow skip)
        assert (
            outcome_is_error(ToolDenied(call_id="x", tool_name="t", reason="r", details="d"))
            is False
        )

    def test_outcome_is_retryable(self):
        from brain.agent.tool_outcomes import (
            ToolDenied,
            ToolFailure,
            ToolTimeout,
            outcome_is_retryable,
        )

        assert (
            outcome_is_retryable(
                ToolTimeout(call_id="x", tool_name="t", deadline_s=0, elapsed_ms=0, retryable=True)
            )
            is True
        )
        assert (
            outcome_is_retryable(
                ToolTimeout(call_id="x", tool_name="t", deadline_s=0, elapsed_ms=0, retryable=False)
            )
            is False
        )
        assert (
            outcome_is_retryable(
                ToolFailure(call_id="x", tool_name="t", error="e", retryable=True, elapsed_ms=0)
            )
            is True
        )
        assert (
            outcome_is_retryable(
                ToolFailure(call_id="x", tool_name="t", error="e", retryable=False, elapsed_ms=0)
            )
            is False
        )
        # Denied is not retryable
        assert (
            outcome_is_retryable(ToolDenied(call_id="x", tool_name="t", reason="r", details="d"))
            is False
        )

    def test_blocks_tool_non_retryable_failure(self):
        from brain.agent.tool_outcomes import ToolFailure, outcome_blocks_tool

        assert (
            outcome_blocks_tool(
                ToolFailure(call_id="x", tool_name="t", error="e", retryable=False, elapsed_ms=0)
            )
            is True
        )
        assert (
            outcome_blocks_tool(
                ToolFailure(call_id="x", tool_name="t", error="e", retryable=True, elapsed_ms=0)
            )
            is False
        )


# ---------------------------------------------------------------------------
# ArtifactStore
# ---------------------------------------------------------------------------


class TestArtifactStore:
    def test_store_and_retrieve(self, tmp_path):
        from brain.agent.artifact_store import ArtifactStore

        store = ArtifactStore(base_dir=tmp_path)
        ref = store.store("sess1", "hello world", tool_name="test_tool")
        assert ref.artifact_id.startswith("art_")
        assert ref.size_bytes > 0
        content = store.retrieve(ref.artifact_id)
        assert content == "hello world"

    def test_retrieve_missing_returns_none(self, tmp_path):
        from brain.agent.artifact_store import ArtifactStore

        store = ArtifactStore(base_dir=tmp_path)
        assert store.retrieve("nonexistent") is None

    def test_ttl_expiry(self, tmp_path):
        from brain.agent.artifact_store import ArtifactStore

        store = ArtifactStore(base_dir=tmp_path, default_ttl_s=0)
        ref = store.store("sess1", "data", ttl_s=0)
        # Immediately expired
        assert ref.is_expired is True or store.retrieve(ref.artifact_id) is None

    def test_cleanup_session(self, tmp_path):
        from brain.agent.artifact_store import ArtifactStore

        store = ArtifactStore(base_dir=tmp_path)
        store.store("sessA", "data1")
        store.store("sessA", "data2")
        store.store("sessB", "data3")
        removed = store.cleanup_session("sessA")
        assert removed == 2
        stats = store.stats()
        assert stats["artifact_count"] == 1

    def test_cleanup_expired(self, tmp_path):
        from brain.agent.artifact_store import ArtifactStore

        store = ArtifactStore(base_dir=tmp_path)
        store.store("s1", "live", ttl_s=3600)
        store.store("s1", "expired", ttl_s=0)
        # wait for the 0-TTL to actually expire (may need small sleep)
        import time

        time.sleep(0.01)
        removed = store.cleanup_expired()
        assert removed >= 1

    def test_summary_capped_at_200_chars(self, tmp_path):
        from brain.agent.artifact_store import ArtifactStore

        store = ArtifactStore(base_dir=tmp_path)
        content = "x" * 500
        ref = store.store("s1", content)
        assert len(ref.summary) <= 200

    def test_stats_counts(self, tmp_path):
        from brain.agent.artifact_store import ArtifactStore

        store = ArtifactStore(base_dir=tmp_path)
        store.store("s1", "a" * 100)
        store.store("s1", "b" * 200)
        stats = store.stats()
        assert stats["artifact_count"] == 2
        assert stats["total_bytes"] >= 300

    def test_to_model_hint_keys(self, tmp_path):
        from brain.agent.artifact_store import ArtifactStore

        store = ArtifactStore(base_dir=tmp_path)
        ref = store.store("s1", "payload")
        hint = ref.to_model_hint()
        assert "artifact_reference" in hint
        assert "file_path" in hint
        assert "hint" in hint


# ---------------------------------------------------------------------------
# ReplayControl
# ---------------------------------------------------------------------------


class TestReplayControl:
    def _spec(self, idempotent: bool):
        m = MagicMock()
        m.idempotent = idempotent
        return m

    def test_first_call_never_skipped(self):
        from brain.agent.replay_control import ReplayControl

        rc = ReplayControl()
        skip, _ = rc.should_skip("search", {"q": "hi"}, self._spec(True))
        assert skip is False

    def test_idempotent_success_skipped(self):
        from brain.agent.replay_control import ReplayControl

        rc = ReplayControl()
        spec = self._spec(True)
        rc.record_success("search", {"q": "hi"}, spec)
        skip, reason = rc.should_skip("search", {"q": "hi"}, spec)
        assert skip is True
        assert "duplicate" in reason

    def test_idempotent_failure_not_skipped(self):
        from brain.agent.replay_control import ReplayControl

        rc = ReplayControl()
        spec = self._spec(True)
        rc.record_failure("search", {"q": "hi"}, spec)
        skip, _ = rc.should_skip("search", {"q": "hi"}, spec)
        assert skip is False  # allow retry

    def test_idempotent_timeout_not_skipped(self):
        from brain.agent.replay_control import ReplayControl

        rc = ReplayControl()
        spec = self._spec(True)
        rc.record_timeout("search", {"q": "hi"}, spec)
        skip, _ = rc.should_skip("search", {"q": "hi"}, spec)
        assert skip is False  # allow retry

    def test_non_idempotent_always_allowed(self):
        from brain.agent.replay_control import ReplayControl

        rc = ReplayControl()
        spec = self._spec(False)
        rc.record_success("send_email", {"to": "x"}, spec)
        # Same args, non-idempotent → never skip
        skip, _ = rc.should_skip("send_email", {"to": "x"}, spec)
        assert skip is False

    def test_no_spec_treated_as_idempotent(self):
        from brain.agent.replay_control import ReplayControl

        rc = ReplayControl()
        rc.record_success("mystery_tool", {"a": 1}, None)
        skip, _ = rc.should_skip("mystery_tool", {"a": 1}, None)
        assert skip is True  # conservative dedup

    def test_different_args_not_skipped(self):
        from brain.agent.replay_control import ReplayControl

        rc = ReplayControl()
        spec = self._spec(True)
        rc.record_success("search", {"q": "first"}, spec)
        skip, _ = rc.should_skip("search", {"q": "second"}, spec)
        assert skip is False

    def test_history_size(self):
        from brain.agent.replay_control import ReplayControl

        rc = ReplayControl()
        spec = self._spec(True)
        rc.record_success("t1", {}, spec)
        rc.record_success("t2", {}, spec)
        assert rc.history_size() == 2


# ---------------------------------------------------------------------------
# ToolScheduler
# ---------------------------------------------------------------------------


def _make_call(name: str, call_id: str = "") -> Any:
    from brain.providers.base import ToolCall

    return ToolCall(id=call_id or name, name=name, arguments={})


def _make_registry(safety_map: dict[str, str]) -> Any:
    reg = MagicMock()
    reg._get_tool_safety_class = lambda name: safety_map.get(name, "READ_ONLY")
    tools = {}
    for name, safety in safety_map.items():
        spec = MagicMock()
        spec.safety_class = safety
        spec.metadata = {}
        tools[name] = spec
    reg.tools = tools
    return reg


class TestToolScheduler:
    def test_single_call_sequential(self):
        from brain.agent.tool_scheduler import ToolScheduler

        reg = _make_registry({"search": "READ_ONLY"})
        waves = ToolScheduler().schedule([_make_call("search")], reg)
        assert len(waves) == 1
        assert waves[0].parallel is False

    def test_two_readonly_parallel(self):
        from brain.agent.tool_scheduler import ToolScheduler

        reg = _make_registry({"a": "READ_ONLY", "b": "READ_ONLY"})
        waves = ToolScheduler().schedule([_make_call("a"), _make_call("b")], reg)
        # Should produce one parallel wave
        parallel = [w for w in waves if w.parallel]
        assert len(parallel) == 1
        assert len(parallel[0].calls) == 2

    def test_local_write_always_sequential(self):
        from brain.agent.tool_scheduler import ToolScheduler

        reg = _make_registry(
            {
                "read1": "READ_ONLY",
                "write1": "LOCAL_WRITE",
                "write2": "LOCAL_WRITE",
            }
        )
        waves = ToolScheduler().schedule(
            [_make_call("read1"), _make_call("write1"), _make_call("write2")], reg
        )
        write_waves = [w for w in waves if any(c.name.startswith("write") for c in w.calls)]
        for ww in write_waves:
            assert ww.parallel is False

    def test_network_sequential(self):
        from brain.agent.tool_scheduler import ToolScheduler

        reg = _make_registry({"net": "NETWORK"})
        waves = ToolScheduler().schedule([_make_call("net")], reg)
        assert waves[0].parallel is False

    def test_parallel_disabled_all_sequential(self):
        from brain.agent.tool_scheduler import ToolScheduler

        reg = _make_registry({"a": "READ_ONLY", "b": "READ_ONLY"})
        waves = ToolScheduler().schedule(
            [_make_call("a"), _make_call("b")], reg, parallel_enabled=False
        )
        # One sequential wave with both calls
        assert len(waves) == 1
        assert waves[0].parallel is False

    def test_empty_calls_returns_empty(self):
        from brain.agent.tool_scheduler import ToolScheduler

        waves = ToolScheduler().schedule([], MagicMock())
        assert waves == []

    def test_resource_overlap_flushes_parallel_batch(self):
        from brain.agent.tool_scheduler import ToolScheduler

        reg = MagicMock()
        reg._get_tool_safety_class = lambda n: "READ_ONLY"
        # Both tools declare the same resource key
        spec = MagicMock()
        spec.metadata = {"resource_keys": ["vault"]}
        reg.tools = {"tool_a": spec, "tool_b": spec}

        waves = ToolScheduler().schedule([_make_call("tool_a"), _make_call("tool_b")], reg)
        # Should NOT be in the same parallel wave
        parallel = [w for w in waves if w.parallel]
        assert not parallel or all(len(w.calls) == 1 for w in parallel)


# ---------------------------------------------------------------------------
# TurnPreparer
# ---------------------------------------------------------------------------


class TestTurnPreparer:
    def _make_preparer(self, **kwargs):
        from brain.agent.turn_preparer import TurnPreparer

        defaults = dict(
            provider=MagicMock(name="anthropic", model="claude-3"),
            system_prompt="You are an assistant.",
            prompt_id="test.prompt",
            prompt_version="1",
            prompt_tags=frozenset({"chat"}),
            prompt_engine="minimal",
            prompt_variables=("var1",),
            run_context_metadata={},
            event_log=MagicMock(),
        )
        defaults.update(kwargs)
        return TurnPreparer(**defaults)

    def test_prepare_returns_frozen(self):
        from brain.agent.turn_preparer import TurnPreparation

        p = self._make_preparer()
        result = p.prepare(
            session_id="s1",
            history=[],
            user_message="Hello",
            context_pack={"facts": []},
            memory_context_text="",
            runtime_provider="anthropic",
            runtime_model="claude-3",
            skill_context=None,
            system_prompt_override="You are an assistant.",
        )
        assert isinstance(result, TurnPreparation)
        assert isinstance(result.messages, tuple)  # immutable

    def test_prompt_render_hash_is_per_turn(self):
        """Two calls with different system_prompt_override must produce different hashes."""
        p = self._make_preparer()
        base_args = dict(
            session_id="s1",
            history=[],
            user_message="Q",
            context_pack={},
            memory_context_text="",
            runtime_provider="",
            runtime_model="",
            skill_context=None,
        )
        r1 = p.prepare(**base_args, system_prompt_override="Prompt A")
        r2 = p.prepare(**base_args, system_prompt_override="Prompt B")
        assert r1.prompt_render_hash != r2.prompt_render_hash

    def test_messages_include_user_turn(self):
        p = self._make_preparer()
        result = p.prepare(
            session_id="s1",
            history=[],
            user_message="What is AI?",
            context_pack={},
            memory_context_text="",
            runtime_provider="",
            runtime_model="",
            skill_context=None,
            system_prompt_override="You are helpful.",
        )
        user_msgs = [m for m in result.messages if m.get("role") == "user"]
        assert any("What is AI?" in m["content"] for m in user_msgs)

    def test_empty_context_pack_is_not_rendered(self):
        p = self._make_preparer()
        result = p.prepare(
            session_id="s1",
            history=[],
            user_message="Hello",
            context_pack={"query": "Hello", "relevant_facts": [], "quality": {"confidence": 0.0}},
            memory_context_text="",
            runtime_provider="",
            runtime_model="",
            skill_context=None,
            system_prompt_override="sys",
        )
        assert not any(
            "Context Pack for this turn:" in str(message.get("content", ""))
            for message in result.messages
        )

    def test_non_empty_context_pack_is_rendered(self):
        p = self._make_preparer()
        result = p.prepare(
            session_id="s1",
            history=[],
            user_message="What next?",
            context_pack={
                "query": "What next?",
                "relevant_facts": [{"source_anchor": "vault/plan.md#1", "content": "Ship it."}],
            },
            memory_context_text="",
            runtime_provider="",
            runtime_model="",
            skill_context=None,
            system_prompt_override="sys",
        )
        assert any(
            "Context Pack for this turn:" in str(message.get("content", ""))
            for message in result.messages
        )

    def test_history_appended(self):
        p = self._make_preparer()
        history = [
            {"role": "user", "content": "First Q"},
            {"role": "assistant", "content": "First A"},
        ]
        result = p.prepare(
            session_id="s1",
            history=history,
            user_message="Follow-up",
            context_pack={},
            memory_context_text="",
            runtime_provider="",
            runtime_model="",
            skill_context=None,
            system_prompt_override="sys",
        )
        roles = [m["role"] for m in result.messages]
        assert "user" in roles
        assert "assistant" in roles

    def test_resolved_provider_passthrough(self):
        p = self._make_preparer()
        result = p.prepare(
            session_id="s1",
            history=[],
            user_message="Q",
            context_pack={},
            memory_context_text="",
            runtime_provider="openai",
            runtime_model="gpt-4",
            skill_context=None,
            system_prompt_override="sys",
        )
        assert result.resolved_provider == "openai"
        assert result.resolved_model == "gpt-4"

    def test_context_hash_stable(self):
        p = self._make_preparer()
        pack = {"facts": [{"id": 1}]}
        kwargs = dict(
            session_id="s1",
            history=[],
            user_message="Q",
            context_pack=pack,
            memory_context_text="",
            runtime_provider="",
            runtime_model="",
            skill_context=None,
            system_prompt_override="sys",
        )
        r1 = p.prepare(**kwargs)
        r2 = p.prepare(**kwargs)
        assert r1.context_hash == r2.context_hash


# ---------------------------------------------------------------------------
# BoundedToolExecutor
# ---------------------------------------------------------------------------


class TestBoundedToolExecutor:
    def _make_executor(self, *, tools_registry=None, artifact_store=None):
        import pathlib
        import tempfile

        from brain.agent.artifact_store import ArtifactStore
        from brain.agent.tool_executor_v2 import BoundedToolExecutor

        if tools_registry is None:
            tools_registry = MagicMock()
            tools_registry.permission_mode = MagicMock(value="normal")
            tools_registry._get_tool_safety_class = MagicMock(return_value="READ_ONLY")

        if artifact_store is None:
            artifact_store = ArtifactStore(base_dir=pathlib.Path(tempfile.mkdtemp()) / "arts")

        return BoundedToolExecutor(
            tools_registry=tools_registry,
            callbacks=MagicMock(),
            event_log=MagicMock(),
            checkpoint_store=None,
            artifact_store=artifact_store,
            thinking_manager=MagicMock(),
        )

    def _make_state(self, timeout_s: float = 60):
        from brain.agent.turn_budget import TurnBudget
        from brain.agent.turn_state import TurnRuntimeState

        return TurnRuntimeState(
            session_id="exec-sess",
            budget=TurnBudget.create(timeout_s=timeout_s),
        )

    def _make_call(self, name="test_tool", call_id="call1", args=None):
        from brain.providers.base import ToolCall

        return ToolCall(id=call_id, name=name, arguments=args or {})

    def _make_budget(self, timeout_s: float = 60):
        from brain.agent.turn_budget import TurnBudget

        return TurnBudget.create(timeout_s=timeout_s)

    def test_expired_budget_returns_denied(self):
        """When the turn is already past deadline, execute() returns ToolDenied immediately."""
        from brain.agent.tool_outcomes import ToolDenied

        exe = self._make_executor()
        state = self._make_state()
        budget = self._make_budget(timeout_s=-1)  # already expired

        result = exe.execute(
            self._make_call(),
            state,
            web_mode="off",
            budget=budget,
            tool_timeout_cap_s=10,
        )
        assert isinstance(result, ToolDenied)
        assert result.reason == "deadline"

    def test_successful_execution_returns_result(self):
        from brain.agent.tool_outcomes import ToolExecutionResult

        tools = MagicMock()
        tools.permission_mode = MagicMock(value="normal")
        tool_result = MagicMock()
        tool_result.status = "ok"
        tool_result.error = None
        tool_result.artifacts = []
        tool_result.citations = []
        tool_result.risk_tags = []
        tool_result.telemetry = {}
        tool_result.to_legacy_dict = MagicMock(return_value={"answer": "42"})
        tools.run_with_context = MagicMock(return_value=tool_result)

        exe = self._make_executor(tools_registry=tools)
        state = self._make_state()
        budget = self._make_budget(timeout_s=60)

        result = exe.execute(
            self._make_call("test_tool"),
            state,
            web_mode="on",
            budget=budget,
            tool_timeout_cap_s=10,
        )
        assert isinstance(result, ToolExecutionResult)
        assert result.output == {"answer": "42"}

    def test_tool_failure_returns_failure(self):
        from brain.agent.tool_outcomes import ToolFailure

        tools = MagicMock()
        tools.permission_mode = MagicMock(value="normal")
        tool_result = MagicMock()
        tool_result.status = "error"
        tool_result.error = "boom"
        tool_result.artifacts = []
        tool_result.citations = []
        tool_result.risk_tags = []
        tool_result.telemetry = {}
        tool_result.to_legacy_dict = MagicMock(return_value={"error": "boom"})
        tools.run_with_context = MagicMock(return_value=tool_result)

        exe = self._make_executor(tools_registry=tools)
        state = self._make_state()
        budget = self._make_budget(timeout_s=60)

        result = exe.execute(
            self._make_call(),
            state,
            web_mode="on",
            budget=budget,
            tool_timeout_cap_s=10,
        )
        assert isinstance(result, ToolFailure)
        assert "boom" in result.error

    def test_web_search_disabled_returns_failure(self):
        from brain.agent.tool_outcomes import ToolFailure

        exe = self._make_executor()
        state = self._make_state()
        budget = self._make_budget(timeout_s=60)

        result = exe.execute(
            self._make_call("web_search"),
            state,
            web_mode="off",
            budget=budget,
            tool_timeout_cap_s=10,
        )
        assert isinstance(result, ToolFailure)

    def test_timeout_returns_tool_timeout(self):
        from brain.agent.tool_outcomes import ToolTimeout

        tools = MagicMock()
        tools.permission_mode = MagicMock(value="normal")

        def slow_tool(*args, **kwargs):
            time.sleep(2)
            return MagicMock(
                status="ok",
                error=None,
                artifacts=[],
                citations=[],
                risk_tags=[],
                telemetry={},
                to_legacy_dict=lambda: {},
            )

        tools.run_with_context = slow_tool

        exe = self._make_executor(tools_registry=tools)
        state = self._make_state(timeout_s=60)
        budget = self._make_budget(timeout_s=60)

        result = exe.execute(
            self._make_call(),
            state,
            web_mode="on",
            budget=budget,
            tool_timeout_cap_s=0.2,  # 200ms cap
        )
        assert isinstance(result, ToolTimeout)

    def test_oversized_output_returns_artifact_reference(self, tmp_path):
        from brain.agent.artifact_store import ArtifactStore
        from brain.agent.tool_outcomes import ToolArtifactReference

        artifact_store = ArtifactStore(base_dir=tmp_path / "arts")

        tools = MagicMock()
        tools.permission_mode = MagicMock(value="normal")
        # Use entries list with 201 items each ~80 chars → after compaction ~200*80=16000 chars > 12k  # noqa: E501
        big_entries = [{"id": i, "text": "a" * 60} for i in range(201)]
        tool_result = MagicMock()
        tool_result.status = "ok"
        tool_result.error = None
        tool_result.artifacts = []
        tool_result.citations = []
        tool_result.risk_tags = []
        tool_result.telemetry = {}
        tool_result.to_legacy_dict = MagicMock(return_value={"entries": big_entries})
        tools.run_with_context = MagicMock(return_value=tool_result)

        exe = self._make_executor(tools_registry=tools, artifact_store=artifact_store)
        state = self._make_state()
        budget = self._make_budget(timeout_s=60)

        result = exe.execute(
            self._make_call(),
            state,
            web_mode="on",
            budget=budget,
            tool_timeout_cap_s=10,
        )
        assert isinstance(result, ToolArtifactReference)
        assert result.artifact_id.startswith("art_")

    def test_large_apple_day_summary_stays_inline_for_model(self, tmp_path):
        from brain.agent.artifact_store import ArtifactStore
        from brain.agent.tool_outcomes import ToolExecutionResult

        artifact_store = ArtifactStore(base_dir=tmp_path / "arts")

        tools = MagicMock()
        tools.permission_mode = MagicMock(value="normal")
        big_events = [
            {
                "event_id": f"evt_{i}",
                "stable_ref": f"cal/evt_{i}",
                "title": f"Planning review {i}",
                "start_at": "2026-05-22T09:00:00+05:30",
                "end_at": "2026-05-22T09:30:00+05:30",
                "notes": "agenda " * 1000,
                "attendees": [
                    {
                        "person": {
                            "display_name": f"Person {j}",
                            "email": f"person{j}@example.com",
                        },
                        "status": "accepted",
                    }
                    for j in range(20)
                ],
                "all_day": False,
                "source_mode": "native",
            }
            for i in range(80)
        ]
        unread = [
            {
                "message_id": f"msg_{i}",
                "stable_ref": f"mail/msg_{i}",
                "subject": f"Prep {i}",
                "sender": {"email": "pm@example.com"},
                "received_at": "2026-05-22T08:00:00+05:30",
                "unread": True,
                "body_text": "details " * 2000,
                "source_mode": "native",
            }
            for i in range(40)
        ]
        tool_result = MagicMock()
        tool_result.status = "ok"
        tool_result.error = None
        tool_result.artifacts = []
        tool_result.citations = []
        tool_result.risk_tags = []
        tool_result.telemetry = {}
        tool_result.to_legacy_dict = MagicMock(
            return_value={
                "provider": "native",
                "window_start": "2026-05-22T00:00:00+05:30",
                "window_end": "2026-05-23T00:00:00+05:30",
                "summary": "80 actionable event(s) in the next day.",
                "events": big_events,
                "actionable_events": big_events,
                "low_salience_events": [],
                "low_salience_reasons": {},
                "unread_messages": unread,
            }
        )
        tools.run_with_context = MagicMock(return_value=tool_result)

        exe = self._make_executor(tools_registry=tools, artifact_store=artifact_store)
        state = self._make_state()
        budget = self._make_budget(timeout_s=60)

        result = exe.execute(
            self._make_call("apple_day_summary"),
            state,
            web_mode="on",
            budget=budget,
            tool_timeout_cap_s=10,
        )

        assert isinstance(result, ToolExecutionResult)
        assert result.output["_model_payload"] == "compacted"
        assert result.output["summary"] == "80 actionable event(s) in the next day."
        assert result.output["actionable_events"][0]["title"] == "Planning review 0"
        assert "body_text" not in result.output["unread_messages"][0]
        assert artifact_store.stats()["artifact_count"] == 0


# ---------------------------------------------------------------------------
# ReflectionEngine
# ---------------------------------------------------------------------------


class TestReflectionEngine:
    def _make_engine(self, provider=None):
        from brain.agent.reflection_engine import ReflectionEngine
        from brain.agent.thinking import ThinkingConfig, ThinkingManager, ThinkLevel

        if provider is None:
            provider = MagicMock()
            provider.model = "test-model"
            r = MagicMock()
            r.text = "Looking good."
            r.input_tokens = 10
            r.output_tokens = 5
            provider.generate = MagicMock(return_value=r)

        tm = ThinkingManager(ThinkingConfig(level=ThinkLevel.LOW, reflect_every=1))
        return ReflectionEngine(
            provider=provider,
            thinking_manager=tm,
            callbacks=MagicMock(),
        )

    def _make_budget(self, reflections: int = 4, timeout_s: float = 60):
        from brain.agent.turn_budget import TurnBudget

        return TurnBudget.create(timeout_s=timeout_s, max_reflections=reflections)

    def test_reflect_returns_result(self):
        from brain.agent.thinking import ReflectionResult

        engine = self._make_engine()
        budget = self._make_budget()
        result = engine.reflect(messages=[], tool_results=[], budget=budget)
        assert isinstance(result, ReflectionResult)
        assert result.should_continue is True

    def test_reflection_budget_exhausted_returns_stub(self):
        from brain.agent.thinking import ReflectionResult

        engine = self._make_engine()
        budget = self._make_budget(reflections=0)
        result = engine.reflect(messages=[], tool_results=[], budget=budget)
        assert isinstance(result, ReflectionResult)
        assert "budget" in result.reflection.lower()

    def test_expired_deadline_returns_stub(self):
        from brain.agent.thinking import ReflectionResult

        engine = self._make_engine()
        budget = self._make_budget(reflections=4, timeout_s=-1)  # already expired
        result = engine.reflect(messages=[], tool_results=[], budget=budget)
        assert isinstance(result, ReflectionResult)
        assert "deadline" in result.reflection.lower() or result.should_continue is True

    def test_provider_failure_returns_stub(self):
        from brain.agent.thinking import ReflectionResult

        provider = MagicMock()
        provider.model = "test"
        provider.generate = MagicMock(side_effect=RuntimeError("network error"))

        engine = self._make_engine(provider=provider)
        budget = self._make_budget()
        result = engine.reflect(messages=[], tool_results=[], budget=budget)
        assert isinstance(result, ReflectionResult)
        assert result.should_continue is True  # never raises

    def test_should_reflect_delegated(self):
        engine = self._make_engine()
        # should_reflect is delegated to ThinkingManager
        assert isinstance(engine.should_reflect(), bool)


# ---------------------------------------------------------------------------
# TurnFinalizer
# ---------------------------------------------------------------------------


class TestTurnFinalizer:
    def _make_finalizer(self, **overrides):
        from brain.agent.turn_finalizer import TurnFinalizer

        defaults = dict(
            event_log=MagicMock(),
            callbacks=MagicMock(),
            decision_store=None,
            memory_extractor=None,
            autonomous_research_learner=None,
            provider=MagicMock(),
            prompt_id="",
            prompt_version="",
            prompt_tags=frozenset(),
            redact_logs=False,
        )
        defaults.update(overrides)
        return TurnFinalizer(**defaults)

    def _base_args(self, **overrides):
        base = dict(
            session_id="fin-sess",
            user_message="Tell me about X",
            final_text="X is great.",
            context_pack={"relevant_facts": []},
            context_hash="abc123",
            prompt_messages=[{"role": "user", "content": "Tell me about X"}],
            prompt_render_hash="h1",
            tool_results=[],
            input_tokens=100,
            output_tokens=50,
            elapsed_ms=500,
            show_citations=False,
            local_citations=[],
            web_citations=[],
            rendered_content_paths=[],
            cache_read_tokens=0,
            cache_creation_tokens=0,
            turn_number=1,
        )
        base.update(overrides)
        return base

    def test_finalize_returns_turn_result(self):
        from brain.agent.harness import TurnResult

        fin = self._make_finalizer()
        result = fin.finalize(**self._base_args())
        assert isinstance(result, TurnResult)
        assert result.text == "X is great."

    def test_citations_appended_when_show_citations(self):
        fin = self._make_finalizer()
        result = fin.finalize(
            **self._base_args(
                show_citations=True,
                local_citations=["vault/note.md"],
                web_citations=[{"title": "Wiki", "url": "https://en.wikipedia.org"}],
            )
        )
        assert "vault/note.md" in result.text
        assert "Wiki" in result.text

    def test_no_citations_when_show_false(self):
        fin = self._make_finalizer()
        result = fin.finalize(**self._base_args(show_citations=False, local_citations=["a/b.md"]))
        assert "a/b.md" not in result.text

    def test_on_usage_called(self):
        cb = MagicMock()
        fin = self._make_finalizer(callbacks=cb)
        fin.finalize(**self._base_args(input_tokens=200, output_tokens=100))
        cb.on_usage.assert_called_once()
        args, kwargs = cb.on_usage.call_args
        assert args == (200, 100)
        assert kwargs["cache_read_tokens"] == 0
        assert kwargs["cache_creation_tokens"] == 0
        assert kwargs["cost_usd"] == 0.0

    def test_on_turn_end_called(self):
        cb = MagicMock()
        fin = self._make_finalizer(callbacks=cb)
        fin.finalize(**self._base_args())
        cb.on_turn_end.assert_called_once_with("fin-sess")

    def test_decision_store_emit_called(self):
        ds = MagicMock()
        el = MagicMock()
        fin = self._make_finalizer(decision_store=ds, event_log=el)
        fin.finalize(
            **self._base_args(
                tool_results=[{"tool_name": "web_search"}],
            )
        )
        ds.emit.assert_called_once()

    def test_memory_extractor_called(self):
        me = MagicMock()
        fin = self._make_finalizer(memory_extractor=me)
        fin.finalize(**self._base_args())
        me.extract_turn.assert_called_once()

    def test_memory_extractor_failure_doesnt_raise(self):
        me = MagicMock()
        me.extract_turn = MagicMock(side_effect=RuntimeError("db error"))
        fin = self._make_finalizer(memory_extractor=me)
        # Should not raise
        fin.finalize(**self._base_args())

    def test_token_counts_in_result(self):
        fin = self._make_finalizer()
        result = fin.finalize(
            **self._base_args(
                input_tokens=300,
                output_tokens=150,
                cache_read_tokens=50,
                cache_creation_tokens=10,
            )
        )
        assert result.input_tokens == 300
        assert result.output_tokens == 150
        assert result.cache_read_tokens == 50
        assert result.cache_creation_tokens == 10

    def test_context_pack_json_in_result(self):
        fin = self._make_finalizer()
        pack = {"relevant_facts": [{"id": 1}]}
        result = fin.finalize(**self._base_args(context_pack=pack))
        assert result.context_pack_json == pack
