"""Tests closing the documented agentic runtime gaps (token counting, critic tier,
cost tracking, replay CLI, _store_episode fix)."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from brain.kernel.run_context import RunBudget, RunContext
from brain.providers.base import ProviderResult
from brain.tasks.model import AgenticRunRecord, Critique, Plan, PlanStep

pytestmark = [pytest.mark.integration]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_plan(steps=None):
    return Plan(goal="test goal", steps=steps or [])


def _make_record(**kwargs):
    defaults = dict(
        goal="test",
        plan=_make_plan(),
        critique=Critique(plan_id="p1", passed=True),
    )
    defaults.update(kwargs)
    return AgenticRunRecord(**defaults)


# ---------------------------------------------------------------------------
# Gap: token counting in LLMPlanner
# ---------------------------------------------------------------------------


class TestTokenCountingPlanner:
    def test_total_tokens_attribute_exists(self):
        from brain.tasks.llm_planner import LLMPlanner

        p = LLMPlanner()
        assert hasattr(p, "total_tokens")
        assert p.total_tokens == 0

    def test_total_tokens_accumulated_on_plan(self):
        from brain.tasks.llm_planner import LLMPlanner

        mock_provider = MagicMock()
        mock_provider.generate.return_value = ProviderResult(
            text='{"steps": [], "stop_conditions": [], "max_iterations": 1}',
            input_tokens=100,
            output_tokens=50,
        )
        mock_router = MagicMock()
        mock_router.for_planning.return_value = mock_provider

        planner = LLMPlanner(router=mock_router)
        ctx = RunContext.create(agent_name="test")
        planner.plan("test goal", ctx)

        assert planner.total_tokens == 150  # 100 + 50

    def test_total_tokens_reset_on_each_plan_call(self):
        from brain.tasks.llm_planner import LLMPlanner

        mock_provider = MagicMock()
        mock_provider.generate.return_value = ProviderResult(
            text='{"steps": [], "stop_conditions": [], "max_iterations": 1}',
            input_tokens=10,
            output_tokens=5,
        )
        mock_router = MagicMock()
        mock_router.for_planning.return_value = mock_provider

        planner = LLMPlanner(router=mock_router)
        ctx = RunContext.create(agent_name="test")
        planner.plan("first goal", ctx)
        planner.plan("second goal", ctx)

        assert planner.total_tokens == 15  # reset, not accumulated across calls

    def test_call_llm_returns_tuple(self):
        from brain.tasks.llm_planner import LLMPlanner

        mock_provider = MagicMock()
        mock_provider.generate.return_value = ProviderResult(
            text="some text", input_tokens=20, output_tokens=10
        )
        mock_router = MagicMock()
        planner = LLMPlanner(router=mock_router)
        result = planner._call_llm(mock_provider, "system", [{"role": "user", "content": "hi"}])

        assert isinstance(result, tuple)
        assert len(result) == 3
        text, in_t, out_t = result
        assert text == "some text"
        assert in_t == 20
        assert out_t == 10

    def test_call_llm_returns_zero_tokens_on_failure(self):
        from brain.tasks.llm_planner import LLMPlanner

        mock_provider = MagicMock()
        mock_provider.generate.side_effect = RuntimeError("provider down")
        mock_router = MagicMock()
        planner = LLMPlanner(router=mock_router)
        text, in_t, out_t = planner._call_llm(mock_provider, "system", [])

        assert text == ""
        assert in_t == 0
        assert out_t == 0


# ---------------------------------------------------------------------------
# Gap: token counting in _AgenticCritic
# ---------------------------------------------------------------------------


class TestTokenCountingCritic:
    def test_total_tokens_attribute_exists(self):
        from brain.agent.agentic import _AgenticCritic

        critic = _AgenticCritic(router=MagicMock())
        assert hasattr(critic, "total_tokens")
        assert critic.total_tokens == 0

    def test_tokens_accumulated_in_eval_criterion(self):
        from brain.agent.agentic import _AgenticCritic

        mock_provider = MagicMock()
        mock_provider.generate.return_value = ProviderResult(
            text='{"passed": true}', input_tokens=30, output_tokens=10
        )
        mock_router = MagicMock()
        mock_router.for_critique.return_value = mock_provider

        critic = _AgenticCritic(router=mock_router)
        step = PlanStep(step_id="s1", description="do thing", success_criteria="done")
        artifact = MagicMock()
        artifact.text_output = "output"
        critic._eval_criterion(step, artifact)

        assert critic.total_tokens == 40

    def test_tokens_accumulated_in_constitutional_check(self):
        from brain.agent.agentic import _AgenticCritic

        mock_provider = MagicMock()
        mock_provider.generate.return_value = ProviderResult(
            text='{"passed": true, "issues": []}', input_tokens=50, output_tokens=20
        )
        mock_router = MagicMock()
        mock_router.for_critique.return_value = mock_provider

        critic = _AgenticCritic(router=mock_router)
        critic._constitutional_check(goal="test", final_answer="answer")

        assert critic.total_tokens == 70


# ---------------------------------------------------------------------------
# Gap: total_tokens in AgenticRunRecord
# ---------------------------------------------------------------------------


class TestAgenticRunRecordTokens:
    def test_total_tokens_field_exists(self):
        record = _make_record()
        assert hasattr(record, "total_tokens")
        assert record.total_tokens == 0

    def test_total_tokens_can_be_set(self):
        record = _make_record(total_tokens=1234)
        assert record.total_tokens == 1234

    def test_total_tokens_serialized(self):
        record = _make_record(total_tokens=500)
        data = record.model_dump()
        assert data["total_tokens"] == 500


# ---------------------------------------------------------------------------
# Gap: configurable critic tier
# ---------------------------------------------------------------------------


class TestConfigurableCriticTier:
    def test_critic_default_tier_is_fast(self):
        from brain.agent.agentic import _AgenticCritic

        critic = _AgenticCritic(router=MagicMock())
        assert critic._critic_tier == "fast"

    def test_critic_deep_tier_uses_for_critique_deep(self):
        from brain.agent.agentic import _AgenticCritic

        mock_router = MagicMock()
        mock_deep = MagicMock()
        mock_router.for_critique_deep.return_value = mock_deep

        critic = _AgenticCritic(router=mock_router, critic_tier="deep")
        provider = critic._provider()

        mock_router.for_critique_deep.assert_called_once()
        assert provider is mock_deep

    def test_critic_fast_tier_uses_for_critique(self):
        from brain.agent.agentic import _AgenticCritic

        mock_router = MagicMock()
        mock_fast = MagicMock()
        mock_router.for_critique.return_value = mock_fast

        critic = _AgenticCritic(router=mock_router, critic_tier="fast")
        provider = critic._provider()

        mock_router.for_critique.assert_called_once()
        assert provider is mock_fast

    def test_model_router_has_for_critique_deep(self):
        from brain.providers.router import ModelRouter

        router = ModelRouter()
        assert hasattr(router, "for_critique_deep")
        assert callable(router.for_critique_deep)

    def test_agentic_runtime_accepts_critic_tier(self):
        from brain.agent.agentic import AgenticRuntime

        rt = AgenticRuntime(critic_tier="deep")
        assert rt._critic_tier == "deep"


# ---------------------------------------------------------------------------
# Gap: per-step cost tracking
# ---------------------------------------------------------------------------


class TestCostTracking:
    def test_run_budget_has_add_cost(self):
        budget = RunBudget()
        assert hasattr(budget, "add_cost")

    def test_add_cost_atomic(self):
        import threading

        budget = RunBudget(max_cost_usd_cents=100.0)
        barrier = threading.Barrier(20)

        def worker():
            barrier.wait()
            budget.add_cost(1.0)

        threads = [threading.Thread(target=worker) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert budget.cost_usd_cents_used == pytest.approx(20.0)

    def test_run_budget_has_cost_budget_exceeded(self):
        budget = RunBudget(max_cost_usd_cents=5.0)
        assert not budget.cost_budget_exceeded()
        budget.add_cost(6.0)
        assert budget.cost_budget_exceeded()

    def test_estimate_cost_fast_tier(self):
        from brain.agent.agentic import _estimate_cost_cents

        cost = _estimate_cost_cents(1000, 500, tier="fast")
        assert cost > 0
        assert cost < 0.1  # FAST should be cheap

    def test_estimate_cost_deep_tier_more_than_fast(self):
        from brain.agent.agentic import _estimate_cost_cents

        fast = _estimate_cost_cents(1000, 500, tier="fast")
        deep = _estimate_cost_cents(1000, 500, tier="deep")
        assert deep > fast


# ---------------------------------------------------------------------------
# Gap: _store_episode fix (correct import + method)
# ---------------------------------------------------------------------------


class TestStoreEpisodeFix:
    def test_store_episode_does_not_raise_on_valid_record(self):
        """_store_episode() must not raise — failures are silently logged."""
        from brain.agent.agentic import _store_episode

        record = _make_record(run_id="ag_test123")
        ctx = RunContext.create(agent_name="test")
        # Should not raise even if settings/paths fail
        with patch("brain.config.get_settings", side_effect=RuntimeError("no config")):
            _store_episode(record, ctx)  # must not propagate

    def test_store_episode_writes_json_file(self, tmp_path):
        from brain.agent.agentic import _store_episode

        record = _make_record(run_id="ag_abc123")
        ctx = RunContext.create(agent_name="test")

        mock_settings = MagicMock()
        mock_settings.paths.runs_dir = tmp_path / "runs"

        with patch("brain.config.get_settings", return_value=mock_settings):
            _store_episode(record, ctx)

        run_file = tmp_path / "runs" / "ag_abc123.json"
        assert run_file.exists()
        data = json.loads(run_file.read_text())
        assert data["run_id"] == "ag_abc123"
        assert data["goal"] == "test"

    def test_store_episode_uses_correct_memory_bundle_api(self):
        """Verify it uses MemoryBundle.create() + .put(), not .store()."""
        from brain.agent.agentic import _store_episode
        from brain.kernel.memory import EpisodicMemory

        record = _make_record()
        ctx = RunContext.create(agent_name="test")

        mock_episodic = MagicMock(spec=EpisodicMemory)
        mock_bundle = MagicMock()
        mock_bundle.episodic = mock_episodic

        with (
            patch("brain.kernel.memory.MemoryBundle.create", return_value=mock_bundle),
            patch("brain.config.get_settings", side_effect=RuntimeError("no config")),
        ):
            _store_episode(record, ctx)

        # Verify it called .put() — and since spec=EpisodicMemory, .store() would
        # raise AttributeError if called (EpisodicMemory has no .store method)
        mock_episodic.put.assert_called_once()
        call_kwargs = mock_episodic.put.call_args
        assert call_kwargs is not None


# ---------------------------------------------------------------------------
# Gap: replay CLI
# ---------------------------------------------------------------------------


class TestReplayCLI:
    def test_history_shows_no_runs_message_when_empty(self, tmp_path):
        from typer.testing import CliRunner

        from brain.cli import app

        mock_settings = MagicMock()
        mock_settings.paths.runs_dir = tmp_path / "nonexistent"

        runner = CliRunner()
        with patch("brain.config.get_settings", return_value=mock_settings):
            result = runner.invoke(app, ["agentic", "history"])

        assert result.exit_code == 0
        assert (
            "No runs" in result.output
            or "No stored" in result.output
            or "not found" in result.output.lower()
        )

    def test_history_lists_stored_runs(self, tmp_path):
        from typer.testing import CliRunner

        from brain.cli import app

        runs_dir = tmp_path / "runs"
        runs_dir.mkdir()
        record = _make_record(run_id="ag_hist001", wall_ms=500)
        (runs_dir / "ag_hist001.json").write_text(
            json.dumps(record.model_dump(mode="json")), encoding="utf-8"
        )

        mock_settings = MagicMock()
        mock_settings.paths.runs_dir = runs_dir

        runner = CliRunner()
        with patch("brain.config.get_settings", return_value=mock_settings):
            result = runner.invoke(app, ["agentic", "history"])

        assert result.exit_code == 0
        assert "ag_hist001" in result.output

    def test_replay_not_found_exits_nonzero(self, tmp_path):
        from typer.testing import CliRunner

        from brain.cli import app

        mock_settings = MagicMock()
        mock_settings.paths.runs_dir = tmp_path / "runs"

        runner = CliRunner()
        with patch("brain.config.get_settings", return_value=mock_settings):
            result = runner.invoke(app, ["agentic", "replay", "ag_doesnotexist"])

        assert result.exit_code != 0

    def test_replay_renders_stored_run(self, tmp_path):
        from typer.testing import CliRunner

        from brain.cli import app

        runs_dir = tmp_path / "runs"
        runs_dir.mkdir()
        record = _make_record(run_id="ag_replay1", goal="test replay goal", total_tokens=42)
        (runs_dir / "ag_replay1.json").write_text(
            json.dumps(record.model_dump(mode="json")), encoding="utf-8"
        )

        mock_settings = MagicMock()
        mock_settings.paths.runs_dir = runs_dir

        runner = CliRunner()
        with patch("brain.config.get_settings", return_value=mock_settings):
            result = runner.invoke(app, ["agentic", "replay", "ag_replay1"])

        assert result.exit_code == 0
        assert "ag_replay1" in result.output
        assert "test replay goal" in result.output

    def test_replay_json_output(self, tmp_path):
        from typer.testing import CliRunner

        from brain.cli import app

        runs_dir = tmp_path / "runs"
        runs_dir.mkdir()
        record = _make_record(run_id="ag_json1")
        (runs_dir / "ag_json1.json").write_text(
            json.dumps(record.model_dump(mode="json")), encoding="utf-8"
        )

        mock_settings = MagicMock()
        mock_settings.paths.runs_dir = runs_dir

        runner = CliRunner()
        with patch("brain.config.get_settings", return_value=mock_settings):
            result = runner.invoke(app, ["agentic", "replay", "ag_json1", "--json"])

        assert result.exit_code == 0
        # Should contain valid JSON with run_id
        assert "ag_json1" in result.output
