"""Tests for plan-mode callbacks and permission_denials field."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from brain.agent.plan_mode import _ALWAYS_ALLOW, PlanModeCallbacks, _format_args
from brain.agent.turn_budget import TurnBudget
from brain.agent.turn_finalizer import TurnFinalizer
from brain.agent.turn_state import TurnRuntimeState

pytestmark = [pytest.mark.integration]


def _make_state() -> TurnRuntimeState:
    budget = TurnBudget.create(timeout_s=10, max_steps=5)
    return TurnRuntimeState(session_id="test-session", budget=budget)


class TestPlanModeAutoApprove:
    def test_auto_approve_allows_any_tool(self):
        cb = PlanModeCallbacks(auto_approve=True)
        result = cb.on_pre_tool_use("write_file", {"path": "foo.py", "content": "x"})
        assert result.allow is True
        assert "write_file" in cb._approved

    def test_auto_approve_does_not_accumulate_denials(self):
        cb = PlanModeCallbacks(auto_approve=True)
        for tool in ("write_file", "delete_file", "run_script"):
            cb.on_pre_tool_use(tool, {})
        assert cb.denied == []

    def test_auto_approve_tracks_approvals(self):
        cb = PlanModeCallbacks(auto_approve=True)
        cb.on_pre_tool_use("read_file", {})
        cb.on_pre_tool_use("write_file", {})
        assert len(cb._approved) == 2


class TestPlanModeAlwaysAllowReads:
    def test_read_only_tool_is_allowed_without_prompt(self):
        cb = PlanModeCallbacks(always_allow_reads=True)
        for name in _ALWAYS_ALLOW:
            result = cb.on_pre_tool_use(name, {"query": "hello"})
            assert result.allow is True, f"Expected {name} to be auto-allowed"

    def test_write_tool_not_auto_allowed(self):
        """A write tool with auto_approve=False, not in ALWAYS_ALLOW → denied without TTY.

        We patch sys.stdin.isatty to False to avoid the interactive prompt."""
        cb = PlanModeCallbacks(always_allow_reads=True, auto_approve=False)
        with patch("sys.stdin") as mock_stdin:
            mock_stdin.isatty.return_value = False
            result = cb.on_pre_tool_use("write_file", {"path": "x"})
        assert result.allow is False
        assert "without an interactive TTY" in (result.reason or "")
        assert cb.denied == ["write_file"]

    def test_always_allow_reads_false_still_prompts_reads(self):
        cb = PlanModeCallbacks(always_allow_reads=False, auto_approve=False)
        with patch("sys.stdin") as mock_stdin:
            mock_stdin.isatty.return_value = False
            result = cb.on_pre_tool_use("read_file", {})
        assert result.allow is False
        assert "without an interactive TTY" in (result.reason or "")
        assert cb.denied == ["read_file"]


class TestPlanModeDenials:
    def test_denied_tool_recorded(self):
        cb = PlanModeCallbacks(auto_approve=False)
        # Simulate user typing "n" — we mock _do_prompt to return False
        with patch.object(cb, "_do_prompt", return_value=False):
            with patch("sys.stdin") as mock_stdin:
                mock_stdin.isatty.return_value = True
                result = cb.on_pre_tool_use("dangerous_tool", {})
        assert result.allow is False
        assert "dangerous_tool" in cb.denied

    def test_approved_tool_not_in_denied(self):
        cb = PlanModeCallbacks(auto_approve=False)
        with patch.object(cb, "_do_prompt", return_value=True):
            with patch("sys.stdin") as mock_stdin:
                mock_stdin.isatty.return_value = True
                result = cb.on_pre_tool_use("write_file", {})
        assert result.allow is True
        assert "write_file" not in cb.denied

    def test_mixed_allow_deny(self):
        cb = PlanModeCallbacks(auto_approve=False)
        responses = [True, False, True, False]
        idx = 0

        def _mock_do_prompt(name, args):
            nonlocal idx
            v = responses[idx % len(responses)]
            idx += 1
            return v

        with patch.object(cb, "_do_prompt", side_effect=_mock_do_prompt):
            with patch("sys.stdin") as mock_stdin:
                mock_stdin.isatty.return_value = True
                tools = ["a", "b", "c", "d"]
                results = [cb.on_pre_tool_use(t, {}) for t in tools]

        allowed = [r.allow for r in results]
        assert allowed == [True, False, True, False]
        assert sorted(cb.denied) == ["b", "d"]

    def test_denied_result_carries_reason(self):
        cb = PlanModeCallbacks(auto_approve=False)
        with patch.object(cb, "_do_prompt", return_value=False):
            with patch("sys.stdin") as mock_stdin:
                mock_stdin.isatty.return_value = True
                result = cb.on_pre_tool_use("bad_tool", {})
        assert result.reason is not None
        assert "bad_tool" in result.reason


class TestPlanModeReset:
    def test_reset_clears_denied(self):
        cb = PlanModeCallbacks(auto_approve=False)
        with patch.object(cb, "_do_prompt", return_value=False):
            with patch("sys.stdin") as mock_stdin:
                mock_stdin.isatty.return_value = True
                cb.on_pre_tool_use("tool_a", {})
        assert cb.denied == ["tool_a"]
        cb.reset()
        assert cb.denied == []

    def test_on_turn_start_resets(self):
        cb = PlanModeCallbacks(auto_approve=False)
        with patch.object(cb, "_do_prompt", return_value=False):
            with patch("sys.stdin") as mock_stdin:
                mock_stdin.isatty.return_value = True
                cb.on_pre_tool_use("tool_a", {})
        cb.on_turn_start("session-1", 2)
        assert cb.denied == []

    def test_reset_clears_approved(self):
        cb = PlanModeCallbacks(auto_approve=True)
        cb.on_pre_tool_use("read_file", {})
        cb.reset()
        assert cb._approved == []


class TestPlanModeYesToAll:
    def test_answer_a_enables_auto_approve_for_subsequent(self):
        cb = PlanModeCallbacks(auto_approve=False)
        call_count = 0

        def _mock_do_prompt(name, args):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                # First call: user chooses "a" (yes-to-all)
                cb._auto_approve = True
                return True
            return True  # Shouldn't be called but safe

        with patch.object(cb, "_do_prompt", side_effect=_mock_do_prompt):
            with patch("sys.stdin") as mock_stdin:
                mock_stdin.isatty.return_value = True
                cb.on_pre_tool_use("write_file", {})
                # Second tool: should not prompt (auto_approve now True)
                result2 = cb.on_pre_tool_use("another_tool", {})
        assert result2.allow is True
        assert call_count == 1  # Only prompted once


class TestFormatArgs:
    def test_empty_args(self):
        assert _format_args({}) == ""

    def test_short_args(self):
        result = _format_args({"path": "foo.py"})
        assert "path" in result
        assert "foo.py" in result

    def test_long_value_truncated(self):
        result = _format_args({"content": "x" * 100})
        assert len(result) < 80

    def test_many_args_limited(self):
        args = {f"k{i}": f"v{i}" for i in range(10)}
        result = _format_args(args)
        assert "+6" in result  # 4 shown + remaining count

    def test_max_len_respected(self):
        args = {"a": "x" * 200}
        result = _format_args(args, max_len=50)
        assert len(result) <= 55  # Small buffer for the "…"


class TestTurnStateDenials:
    def test_field_exists_and_default_empty(self):
        state = _make_state()
        assert state.permission_denials == []

    def test_append_denial(self):
        state = _make_state()
        state.permission_denials.append("write_file")
        state.permission_denials.append("run_script")
        assert state.permission_denials == ["write_file", "run_script"]

    def test_multiple_turns_get_fresh_state(self):
        state1 = _make_state()
        state2 = _make_state()
        state1.permission_denials.append("tool_x")
        # state2 must be independent
        assert state2.permission_denials == []


def _make_finalizer() -> TurnFinalizer:
    event_log = MagicMock()
    event_log.log_chat_message.return_value = "msg-1"
    callbacks = MagicMock()
    return TurnFinalizer(
        event_log=event_log,
        callbacks=callbacks,
        decision_store=None,
        memory_extractor=None,
        autonomous_research_learner=None,
        provider=MagicMock(),
        prompt_id="",
        prompt_version="",
        prompt_tags=frozenset(),
    )


class TestTurnResultDenials:
    def test_default_no_denials(self):
        fin = _make_finalizer()
        result = fin.finalize(
            session_id="s1",
            user_message="hello",
            final_text="hi",
            context_pack={},
            context_hash="",
            prompt_messages=[],
            prompt_render_hash="",
            tool_results=[],
            input_tokens=10,
            output_tokens=5,
            elapsed_ms=100,
            show_citations=False,
            local_citations=[],
            web_citations=[],
            rendered_content_paths=[],
            cache_read_tokens=0,
            cache_creation_tokens=0,
            turn_number=1,
        )
        assert result.permission_denials == []

    def test_denials_passed_through(self):
        fin = _make_finalizer()
        result = fin.finalize(
            session_id="s1",
            user_message="hello",
            final_text="hi",
            context_pack={},
            context_hash="",
            prompt_messages=[],
            prompt_render_hash="",
            tool_results=[],
            input_tokens=10,
            output_tokens=5,
            elapsed_ms=100,
            show_citations=False,
            local_citations=[],
            web_citations=[],
            rendered_content_paths=[],
            cache_read_tokens=0,
            cache_creation_tokens=0,
            turn_number=1,
            permission_denials=["write_file", "run_script"],
        )
        assert result.permission_denials == ["write_file", "run_script"]

    def test_none_denials_becomes_empty_list(self):
        fin = _make_finalizer()
        result = fin.finalize(
            session_id="s1",
            user_message="hello",
            final_text="hi",
            context_pack={},
            context_hash="",
            prompt_messages=[],
            prompt_render_hash="",
            tool_results=[],
            input_tokens=0,
            output_tokens=0,
            elapsed_ms=0,
            show_citations=False,
            local_citations=[],
            web_citations=[],
            rendered_content_paths=[],
            cache_read_tokens=0,
            cache_creation_tokens=0,
            turn_number=1,
            permission_denials=None,
        )
        assert result.permission_denials == []
