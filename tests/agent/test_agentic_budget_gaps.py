"""Tests verifying the second-round agentic budget gap fixes:
- add_prompt_tokens() atomic method
- thinking_budget_tokens in RunBudget.to_dict()
- input/output token split accuracy in LLMPlanner
- max_iterations override in LLMPlanner.plan() and AgenticRuntime.run()
- prompt_tokens_used is incremented via planner and critic
"""

from __future__ import annotations

import threading
from unittest.mock import MagicMock, patch

import pytest

from brain.config import get_settings
from brain.institutional import InstitutionalMemoryRecord, InstitutionalMemoryStore
from brain.kernel.run_context import RunBudget, RunContext
from brain.providers.base import ProviderResult

pytestmark = [pytest.mark.integration]


# ---------------------------------------------------------------------------
# RunBudget.add_prompt_tokens()
# ---------------------------------------------------------------------------


class TestAddPromptTokens:
    def test_add_prompt_tokens_exists(self):
        budget = RunBudget()
        assert hasattr(budget, "add_prompt_tokens")
        assert callable(budget.add_prompt_tokens)

    def test_add_prompt_tokens_increments(self):
        budget = RunBudget()
        budget.add_prompt_tokens(100)
        assert budget.prompt_tokens_used == 100

    def test_add_prompt_tokens_accumulates(self):
        budget = RunBudget()
        budget.add_prompt_tokens(50)
        budget.add_prompt_tokens(30)
        assert budget.prompt_tokens_used == 80

    def test_add_prompt_tokens_atomic(self):
        budget = RunBudget()
        barrier = threading.Barrier(20)

        def worker():
            barrier.wait()
            budget.add_prompt_tokens(10)

        threads = [threading.Thread(target=worker) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert budget.prompt_tokens_used == 200


# ---------------------------------------------------------------------------
# thinking_budget_tokens in RunBudget.to_dict()
# ---------------------------------------------------------------------------


class TestThinkingBudgetInToDict:
    def test_thinking_budget_present_in_to_dict(self):
        budget = RunBudget()
        d = budget.to_dict()
        assert "thinking_budget_tokens" in d

    def test_thinking_budget_default_zero(self):
        budget = RunBudget()
        assert budget.to_dict()["thinking_budget_tokens"] == 0

    def test_thinking_budget_reflects_set_value(self):
        budget = RunBudget(thinking_budget_tokens=8000)
        assert budget.to_dict()["thinking_budget_tokens"] == 8000


# ---------------------------------------------------------------------------
# LLMPlanner token split accuracy
# ---------------------------------------------------------------------------


class TestLLMPlannerTokenSplit:
    def _make_planner_with_mock(self, input_tokens=100, output_tokens=50):
        from brain.tasks.llm_planner import LLMPlanner

        mock_provider = MagicMock()
        mock_provider.generate.return_value = ProviderResult(
            text='{"steps": [], "stop_conditions": [], "max_iterations": 1}',
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
        mock_router = MagicMock()
        mock_router.for_planning.return_value = mock_provider
        return LLMPlanner(router=mock_router)

    def test_input_tokens_attribute_exists(self):
        from brain.tasks.llm_planner import LLMPlanner

        p = LLMPlanner()
        assert hasattr(p, "input_tokens")
        assert p.input_tokens == 0

    def test_output_tokens_attribute_exists(self):
        from brain.tasks.llm_planner import LLMPlanner

        p = LLMPlanner()
        assert hasattr(p, "output_tokens")
        assert p.output_tokens == 0

    def test_input_output_split_tracked_separately(self):
        planner = self._make_planner_with_mock(input_tokens=80, output_tokens=20)
        ctx = RunContext.create(agent_name="test")
        planner.plan("goal", ctx)
        assert planner.input_tokens == 80
        assert planner.output_tokens == 20
        assert planner.total_tokens == 100

    def test_call_llm_returns_three_tuple(self):
        from brain.tasks.llm_planner import LLMPlanner

        mock_provider = MagicMock()
        mock_provider.generate.return_value = ProviderResult(
            text="hello", input_tokens=15, output_tokens=5
        )
        planner = LLMPlanner(router=MagicMock())
        result = planner._call_llm(mock_provider, "sys", [])
        assert len(result) == 3
        text, in_t, out_t = result
        assert text == "hello"
        assert in_t == 15
        assert out_t == 5

    def test_call_llm_failure_returns_zeros(self):
        from brain.tasks.llm_planner import LLMPlanner

        mock_provider = MagicMock()
        mock_provider.generate.side_effect = RuntimeError("down")
        planner = LLMPlanner(router=MagicMock())
        text, in_t, out_t = planner._call_llm(mock_provider, "sys", [])
        assert text == ""
        assert in_t == 0
        assert out_t == 0

    def test_prompt_tokens_wired_to_budget(self):
        """Planner must add input tokens to ctx.budget.prompt_tokens_used."""
        planner = self._make_planner_with_mock(input_tokens=40, output_tokens=10)
        ctx = RunContext.create(agent_name="test")
        planner.plan("goal", ctx)
        assert ctx.budget.prompt_tokens_used == 40

    def test_planner_normalizes_invalid_steps_and_dependencies(self):
        from brain.tasks.llm_planner import LLMPlanner

        plan_json = """
        {
          "steps": [
            {
              "step_id": "s1",
              "description": "Collect context",
              "tool_id": "tool.ok",
              "args": [],
              "depends_on": ["ghost"],
              "success_criteria": "Context collected"
            },
            {
              "step_id": "s1",
              "description": "",
              "tool_id": "tool.missing",
              "args": {"x": 1},
              "depends_on": ["s1", "s2"],
              "success_criteria": null
            },
            {
              "description": "Summarize",
              "depends_on": ["s1", "s1", "ghost"]
            }
          ],
          "stop_conditions": ["done", "", "done"],
          "max_iterations": 99
        }
        """
        mock_provider = MagicMock()
        mock_provider.generate.return_value = ProviderResult(
            text=plan_json,
            input_tokens=20,
            output_tokens=10,
        )
        mock_router = MagicMock()
        mock_router.for_planning.return_value = mock_provider
        planner = LLMPlanner(router=mock_router)

        ctx = RunContext.create(agent_name="test")
        plan = planner.plan("goal", ctx, available_tool_ids=["tool.ok"])

        assert [step.step_id for step in plan.steps] == ["s1", "s2", "s3"]
        assert plan.steps[0].depends_on == []
        assert plan.steps[0].args == {}
        assert plan.steps[1].description == "Plan step 2"
        assert plan.steps[1].tool_id is None
        assert plan.steps[1].depends_on == ["s1"]
        assert plan.steps[2].depends_on == ["s1"]
        assert plan.stop_conditions == ["done", "done"]
        assert plan.max_iterations == 5

    def test_planner_falls_back_when_normalized_plan_has_no_steps(self):
        from brain.tasks.llm_planner import LLMPlanner

        mock_provider = MagicMock()
        mock_provider.generate.side_effect = [
            ProviderResult(
                text='{"steps": ["bad"], "max_iterations": 2}', input_tokens=5, output_tokens=2
            ),
            ProviderResult(
                text='{"steps": ["still bad"], "max_iterations": 3}',
                input_tokens=5,
                output_tokens=2,
            ),
        ]
        mock_router = MagicMock()
        mock_router.for_planning.return_value = mock_provider
        planner = LLMPlanner(router=mock_router)

        ctx = RunContext.create(agent_name="test")
        plan = planner.plan("goal", ctx)

        assert len(plan.steps) == 1
        assert plan.steps[0].description == "Attempt: goal"
        assert plan.max_iterations == 1

    def test_planner_attaches_institutional_precedent_refs(self, test_env):
        from brain.tasks.llm_planner import LLMPlanner

        _ = test_env
        settings = get_settings()
        seeded = InstitutionalMemoryStore(settings.paths.db_path).put(
            InstitutionalMemoryRecord(
                statement="tool.ok has prior blocked institutional history.",
                provenance=["trace_llm_seed_1", "plan_llm_seed_1", "step:s1", "tool.ok"],
                confidence=0.7,
                accepted_by=["memory_steward"],
                protocol_id="constitutional_society_v1",
                metadata={
                    "kind": "tool_reliability",
                    "tool_id": "tool.ok",
                    "outcome": "blocked",
                },
            ),
            source_trace_id="trace_llm_seed_1",
            source_run_id="run_llm_seed_1",
        )
        mock_provider = MagicMock()
        mock_provider.generate.return_value = ProviderResult(
            text=(
                '{"steps": [{"step_id": "s1", "description": "Collect context", "tool_id": "tool.ok"}], '  # noqa: E501
                '"stop_conditions": [], "max_iterations": 1}'
            ),
            input_tokens=20,
            output_tokens=10,
        )
        mock_router = MagicMock()
        mock_router.for_planning.return_value = mock_provider
        planner = LLMPlanner(router=mock_router)

        ctx = RunContext.create(agent_name="test")
        plan = planner.plan("goal", ctx, available_tool_ids=["tool.ok"])

        assert seeded.record_id in plan.verification_refs
        assert any("tool.ok" in note for note in plan.uncertainty)
        assert seeded.record_id in ctx.metadata["institutional_precedent_refs"]


# ---------------------------------------------------------------------------
# max_iterations override
# ---------------------------------------------------------------------------


class TestMaxIterationsOverride:
    def _make_planner(self, max_iterations_from_llm: int = 5):
        from brain.tasks.llm_planner import LLMPlanner

        plan_json = (
            f'{{"steps": [], "stop_conditions": [], "max_iterations": {max_iterations_from_llm}}}'
        )
        mock_provider = MagicMock()
        mock_provider.generate.return_value = ProviderResult(
            text=plan_json, input_tokens=10, output_tokens=5
        )
        mock_router = MagicMock()
        mock_router.for_planning.return_value = mock_provider
        return LLMPlanner(router=mock_router)

    def test_plan_max_iterations_from_llm_by_default(self):
        planner = self._make_planner(max_iterations_from_llm=3)
        ctx = RunContext.create(agent_name="test")
        plan = planner.plan("goal", ctx)
        assert plan.max_iterations == 3

    def test_plan_max_iterations_overridden_when_set(self):
        planner = self._make_planner(max_iterations_from_llm=5)
        ctx = RunContext.create(agent_name="test")
        plan = planner.plan("goal", ctx, max_iterations=2)
        assert plan.max_iterations == 2

    def test_agentic_runtime_accepts_max_iterations(self):
        """AgenticRuntime.run() accepts max_iterations and caps the loop."""
        from brain.agent.agentic import AgenticRuntime
        from brain.tasks.model import Critique, Plan

        mock_plan = Plan(goal="test", steps=[], max_iterations=5)
        mock_critique = Critique(plan_id=mock_plan.plan_id, passed=True)

        with (
            patch("brain.tasks.llm_planner.LLMPlanner") as MockPlanner,
            patch("brain.providers.router.ModelRouter"),
            patch("brain.agent.agentic._AgenticCritic") as MockCritic,
            patch("brain.agent.agentic._store_episode"),
        ):
            MockPlanner.return_value.plan.return_value = mock_plan
            MockPlanner.return_value.input_tokens = 0
            MockPlanner.return_value.output_tokens = 0
            MockPlanner.return_value.total_tokens = 0
            MockCritic.return_value.critique.return_value = mock_critique
            MockCritic.return_value.input_tokens = 0
            MockCritic.return_value.output_tokens = 0
            MockCritic.return_value.total_tokens = 0

            ctx = RunContext.create(agent_name="test")
            runtime = AgenticRuntime()
            runtime.run("test goal", ctx, max_iterations=1)

        # max_iterations=1 passed to planner.plan() as override
        _, call_kwargs = MockPlanner.return_value.plan.call_args
        assert call_kwargs.get("max_iterations") == 1

    def test_cli_run_wires_max_iterations(self):
        """--max-iterations CLI flag reaches runtime.run()."""
        from typer.testing import CliRunner

        from brain.cli import app
        from brain.tasks.model import AgenticRunRecord, Critique, Plan

        plan = Plan(goal="goal", steps=[], max_iterations=5)
        critique = Critique(plan_id=plan.plan_id, passed=True)
        record = AgenticRunRecord(goal="goal", plan=plan, critique=critique)

        runner = CliRunner()
        with (
            patch("brain.agent.agentic.AgenticRuntime") as MockRT,
        ):
            MockRT.return_value.run.return_value = record
            result = runner.invoke(app, ["agentic", "run", "test goal", "--max-iterations", "2"])

        assert result.exit_code == 0
        _, call_kwargs = MockRT.return_value.run.call_args
        assert call_kwargs.get("max_iterations") == 2
