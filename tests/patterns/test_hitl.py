"""Tests for brain.patterns.human_in_loop — HITLAgent."""

from __future__ import annotations

from unittest.mock import MagicMock


from brain.patterns.human_in_loop import (
    HITLAgent,
    HITLResult,
    HITLStep,
    Verdict,
    allow_all,
    block_all,
    block_tools,
)
from brain.providers.base import LLMProvider, ProviderResult


def _mock_provider(*responses: str) -> LLMProvider:
    p = MagicMock(spec=LLMProvider)
    p.generate.side_effect = [ProviderResult(text=r) for r in responses]
    return p


# ---------------------------------------------------------------------------
# Verdict helpers
# ---------------------------------------------------------------------------


class TestVerdict:
    def test_approved_true(self):
        v = Verdict(approved=True)
        assert v.approved is True

    def test_approved_false(self):
        v = Verdict(approved=False, reason="blocked")
        assert v.approved is False
        assert v.reason == "blocked"

    def test_override_input(self):
        v = Verdict(approved=True, override_input="safe_query")
        assert v.override_input == "safe_query"


# ---------------------------------------------------------------------------
# Built-in reviewers
# ---------------------------------------------------------------------------


class TestBuiltinReviewers:
    def _step(self, action: str = "search") -> HITLStep:
        return HITLStep(step_index=0, thought="", action=action, action_input="x")

    def test_allow_all_approves(self):
        assert allow_all(self._step()).approved is True

    def test_block_all_rejects(self):
        verdict = block_all(self._step())
        assert verdict.approved is False

    def test_block_tools_blocks_named(self):
        reviewer = block_tools("delete_file", "write_db")
        assert reviewer(self._step("delete_file")).approved is False
        assert reviewer(self._step("write_db")).approved is False

    def test_block_tools_allows_others(self):
        reviewer = block_tools("delete_file")
        assert reviewer(self._step("search")).approved is True

    def test_block_tools_empty_set(self):
        reviewer = block_tools()
        assert reviewer(self._step("anything")).approved is True


# ---------------------------------------------------------------------------
# HITLAgent — approval flow
# ---------------------------------------------------------------------------


class TestHITLAgentApproval:
    def test_final_answer_no_gate(self):
        provider = _mock_provider("Final Answer: 42")
        agent = HITLAgent(provider=provider, review_fn=allow_all)
        result = agent.run("What is the answer?")
        assert result.answer == "42"
        assert result.ok is True
        assert result.approved_steps == 0  # no tool calls

    def test_tool_call_approved(self):
        provider = _mock_provider(
            "Thought: check\nAction: search\nAction Input: python",
            "Final Answer: a language",
        )
        agent = HITLAgent(
            tools={"search": lambda q: "Python is a language"},
            review_fn=allow_all,
            provider=provider,
        )
        result = agent.run("What is Python?")
        assert result.approved_steps == 1
        assert result.rejected_steps == 0
        assert result.ok is True

    def test_tool_call_rejected_continue(self):
        """Rejected step causes agent to try again, not stop."""
        call_count = [0]

        def reject_first(step: HITLStep) -> Verdict:
            call_count[0] += 1
            if call_count[0] == 1:
                return Verdict(approved=False, reason="first call rejected")
            return Verdict(approved=True)

        provider = _mock_provider(
            "Thought: step 1\nAction: search\nAction Input: query1",
            "Thought: retry\nAction: search\nAction Input: query2",
            "Final Answer: done",
        )
        agent = HITLAgent(
            tools={"search": lambda q: "result"},
            review_fn=reject_first,
            provider=provider,
        )
        result = agent.run("do something")
        assert result.rejected_steps == 1
        assert result.approved_steps >= 1

    def test_stop_on_rejection(self):
        provider = _mock_provider(
            "Thought: try\nAction: delete_file\nAction Input: important.txt",
        )
        agent = HITLAgent(
            tools={"delete_file": lambda f: "deleted"},
            review_fn=block_all,
            provider=provider,
            stop_on_rejection=True,
        )
        result = agent.run("Delete the file")
        assert result.ok is False
        assert result.stopped_by_reviewer is True
        assert result.rejected_steps == 1

    def test_rejection_reasons_recorded(self):
        provider = _mock_provider(
            "Thought: try\nAction: nuke\nAction Input: everything",
            "Final Answer: ok",
        )
        reviewer = block_tools("nuke")
        agent = HITLAgent(
            tools={"nuke": lambda x: "kaboom"},
            review_fn=reviewer,
            provider=provider,
        )
        result = agent.run("nuke everything")
        assert len(result.rejection_reasons) == 1
        step_idx, reason = result.rejection_reasons[0]
        assert step_idx == 0
        assert "nuke" in reason

    def test_override_input_used(self):
        """Reviewer can substitute a safer action_input."""
        captured: list[str] = []

        def _capture(q: str) -> str:
            captured.append(q)
            return "ok"

        def _override(step: HITLStep) -> Verdict:
            return Verdict(approved=True, override_input="safe_query")

        provider = _mock_provider(
            "Thought: check\nAction: search\nAction Input: dangerous_query",
            "Final Answer: done",
        )
        agent = HITLAgent(
            tools={"search": _capture},
            review_fn=_override,
            provider=provider,
        )
        result = agent.run("search for something")
        assert captured == ["safe_query"]
        assert result.approved_steps == 1

    def test_provider_error_returns_error_result(self):
        provider = MagicMock(spec=LLMProvider)
        provider.generate.side_effect = RuntimeError("timeout")
        agent = HITLAgent(provider=provider, review_fn=allow_all)
        result = agent.run("anything")
        assert result.ok is False
        assert result.error is not None

    def test_review_fn_exception_treated_as_reject(self):
        """If review_fn raises, step is treated as rejected (safe default)."""

        def _bad_reviewer(step: HITLStep) -> Verdict:
            raise ValueError("reviewer crashed")

        provider = _mock_provider(
            "Thought: try\nAction: search\nAction Input: x",
            "Final Answer: done",
        )
        agent = HITLAgent(
            tools={"search": lambda q: "result"},
            review_fn=_bad_reviewer,
            provider=provider,
        )
        result = agent.run("do it")
        assert result.rejected_steps >= 1

    def test_unknown_tool_does_not_skip_gate(self):
        """Even unknown tool calls go through the reviewer."""
        approved_actions: list[str] = []

        def _track(step: HITLStep) -> Verdict:
            approved_actions.append(step.action)
            return Verdict(approved=True)

        provider = _mock_provider(
            "Thought: try\nAction: unknown_tool\nAction Input: x",
            "Final Answer: done",
        )
        agent = HITLAgent(provider=provider, review_fn=_track)
        agent.run("test")
        assert "unknown_tool" in approved_actions

    def test_max_steps_returns_result(self):
        provider = _mock_provider(
            *["Thought: go\nAction: search\nAction Input: x" for _ in range(3)]
        )
        agent = HITLAgent(
            tools={"search": lambda q: "result"},
            review_fn=allow_all,
            provider=provider,
            max_steps=3,
        )
        result = agent.run("never ending")
        assert result.ok is False
        assert "max_steps" in (result.error or "")

    def test_result_is_hitl_result_instance(self):
        provider = _mock_provider("Final Answer: yes")
        agent = HITLAgent(provider=provider, review_fn=allow_all)
        result = agent.run("yes?")
        assert isinstance(result, HITLResult)

    def test_default_review_fn_is_allow_all(self):
        """HITLAgent without review_fn defaults to allow_all."""
        provider = _mock_provider(
            "Thought: check\nAction: echo\nAction Input: hi",
            "Final Answer: done",
        )
        agent = HITLAgent(
            tools={"echo": lambda x: x},
            provider=provider,
        )
        result = agent.run("echo hi")
        assert result.approved_steps == 1

    def test_plain_response_treated_as_final(self):
        """Plain LLM response (no structured format) → final answer."""
        provider = _mock_provider("Just a plain answer")
        agent = HITLAgent(provider=provider, review_fn=allow_all)
        result = agent.run("simple")
        assert result.ok is True
        assert result.answer == "Just a plain answer"

    def test_multiple_approved_steps_counted(self):
        provider = _mock_provider(
            "Thought: a\nAction: t1\nAction Input: x1",
            "Thought: b\nAction: t2\nAction Input: x2",
            "Final Answer: done",
        )
        agent = HITLAgent(
            tools={"t1": lambda x: "r1", "t2": lambda x: "r2"},
            review_fn=allow_all,
            provider=provider,
        )
        result = agent.run("two steps")
        assert result.approved_steps == 2
