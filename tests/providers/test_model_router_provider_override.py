"""Tests for ModelRouter.override_provider wiring."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

pytestmark = [pytest.mark.integration]


# ---------------------------------------------------------------------------
# ModelRouter override_provider
# ---------------------------------------------------------------------------


class TestModelRouterOverride:
    def test_default_router_has_no_override(self):
        from brain.providers.router import ModelRouter

        r = ModelRouter()
        assert r._override_provider is None

    def test_override_provider_stored(self):
        from brain.providers.router import ModelRouter

        r = ModelRouter(override_provider="openai")
        assert r._override_provider == "openai"

    def test_invalid_provider_raises(self):
        from brain.providers.router import ModelRouter

        with pytest.raises(ValueError, match="Unknown provider"):
            ModelRouter(override_provider="nonexistent")

    def test_override_replaces_chain_for_fast_tier(self):
        from brain.providers.router import ModelRouter, ModelTier

        r = ModelRouter(override_provider="local")
        with patch("brain.providers.router.make_provider_chain") as mock_chain:
            mock_chain.return_value = MagicMock()
            r.route(ModelTier.FAST)
        chain_args = mock_chain.call_args[0][0]  # first positional = provider_names
        assert chain_args == ["local"]

    def test_override_replaces_chain_for_deep_tier(self):
        from brain.providers.router import ModelRouter, ModelTier

        r = ModelRouter(override_provider="openai")
        with patch("brain.providers.router.make_provider_chain") as mock_chain:
            mock_chain.return_value = MagicMock()
            r.route(ModelTier.DEEP)
        chain_args = mock_chain.call_args[0][0]
        assert chain_args == ["openai"]

    def test_override_preserves_tier_model(self):
        """Provider override must not change the tier's model selection."""
        from brain.providers.router import _DEFAULTS, ModelRouter, ModelTier

        r = ModelRouter(override_provider="openai")
        with patch("brain.providers.router.make_provider_chain") as mock_chain:
            mock_chain.return_value = MagicMock()
            r.route(ModelTier.FAST)
        _, call_kwargs = mock_chain.call_args
        assert call_kwargs["model"] == _DEFAULTS["fast"]["model"]

    def test_override_deep_tier_uses_deep_model(self):
        from brain.providers.router import _DEFAULTS, ModelRouter, ModelTier

        r = ModelRouter(override_provider="openai")
        with patch("brain.providers.router.make_provider_chain") as mock_chain:
            mock_chain.return_value = MagicMock()
            r.route(ModelTier.DEEP)
        _, call_kwargs = mock_chain.call_args
        assert call_kwargs["model"] == _DEFAULTS["deep"]["model"]

    def test_no_override_uses_default_chain(self):
        from brain.providers.router import _DEFAULTS, ModelRouter, ModelTier

        r = ModelRouter()
        with patch("brain.providers.router.make_provider_chain") as mock_chain:
            mock_chain.return_value = MagicMock()
            r.route(ModelTier.FAST)
        chain_args = mock_chain.call_args[0][0]
        assert chain_args == _DEFAULTS["fast"]["providers"]

    def test_self_model_providers_receive_none_model(self):
        """ollama/hf/local overrides must not receive cloud tier model names."""
        from brain.providers.router import _SELF_MODEL_PROVIDERS, ModelRouter, ModelTier

        for provider in _SELF_MODEL_PROVIDERS:
            r = ModelRouter(override_provider=provider)
            with patch("brain.providers.router.make_provider_chain") as mock_chain:
                mock_chain.return_value = MagicMock()
                r.route(ModelTier.DEEP)
            _, call_kwargs = mock_chain.call_args
            assert call_kwargs["model"] is None, (
                f"Expected model=None for self-model provider {provider!r}, "
                f"got {call_kwargs['model']!r}"
            )

    def test_cloud_provider_override_keeps_tier_model(self):
        """openai/anthropic/gemini overrides must still receive the tier model."""
        from brain.providers.router import _DEFAULTS, ModelRouter, ModelTier

        for provider in ("openai", "anthropic", "gemini"):
            r = ModelRouter(override_provider=provider)
            with patch("brain.providers.router.make_provider_chain") as mock_chain:
                mock_chain.return_value = MagicMock()
                r.route(ModelTier.FAST)
            _, call_kwargs = mock_chain.call_args
            assert call_kwargs["model"] == _DEFAULTS["fast"]["model"], (
                f"Expected tier model for cloud provider {provider!r}, got {call_kwargs['model']!r}"
            )

    def test_all_valid_providers_accepted(self):
        from brain.providers.router import _KNOWN_PROVIDERS, ModelRouter

        for p in _KNOWN_PROVIDERS:
            ModelRouter(override_provider=p)  # must not raise

    def test_for_planning_uses_override(self):
        from brain.providers.router import ModelRouter

        r = ModelRouter(override_provider="local")
        with patch("brain.providers.router.make_provider_chain") as mock_chain:
            mock_chain.return_value = MagicMock()
            r.for_planning()
        assert mock_chain.call_args[0][0] == ["local"]

    def test_for_critique_uses_override(self):
        from brain.providers.router import ModelRouter

        r = ModelRouter(override_provider="local")
        with patch("brain.providers.router.make_provider_chain") as mock_chain:
            mock_chain.return_value = MagicMock()
            r.for_critique()
        assert mock_chain.call_args[0][0] == ["local"]

    def test_for_task_routes_fast_for_latency_sensitive_small_context(self, test_env):
        _ = test_env
        from brain.providers.router import ModelRouter

        router = ModelRouter(override_provider="openai")
        with patch("brain.providers.router.make_provider_chain") as mock_chain:
            mock_chain.return_value = MagicMock()
            router.for_task(
                task_type="summarize",
                estimated_context_tokens=500,
                requires_tools=False,
                latency_sensitive=True,
                reasoning_depth="low",
            )
        _, call_kwargs = mock_chain.call_args
        assert call_kwargs["model"] == "claude-haiku-4-5-20251001"

    def test_for_task_routes_deep_when_tools_required(self, test_env):
        _ = test_env
        from brain.providers.router import ModelRouter

        router = ModelRouter(override_provider="openai")
        with patch("brain.providers.router.make_provider_chain") as mock_chain:
            mock_chain.return_value = MagicMock()
            router.for_task(
                task_type="general",
                estimated_context_tokens=500,
                requires_tools=True,
                latency_sensitive=False,
                reasoning_depth="medium",
            )
        _, call_kwargs = mock_chain.call_args
        assert call_kwargs["model"] == "claude-sonnet-4-6"


# ---------------------------------------------------------------------------
# AgenticRuntime wires provider to ModelRouter
# ---------------------------------------------------------------------------


class TestAgenticRuntimeProviderWiring:
    def test_runtime_accepts_provider_param(self):
        from brain.agent.agentic import AgenticRuntime

        rt = AgenticRuntime(provider="openai")
        assert rt._provider_override == "openai"

    def test_runtime_default_provider_is_none(self):
        from brain.agent.agentic import AgenticRuntime

        rt = AgenticRuntime()
        assert rt._provider_override is None

    def test_runtime_passes_override_to_router(self):
        from brain.agent.agentic import AgenticRuntime
        from brain.tasks.model import Critique, Plan

        plan = Plan(goal="g", steps=[], max_iterations=1)
        critique = Critique(plan_id=plan.plan_id, passed=True)

        with (
            patch("brain.tasks.llm_planner.LLMPlanner") as MockPlanner,
            patch("brain.providers.router.ModelRouter") as MockRouter,
            patch("brain.agent.agentic._AgenticCritic") as MockCritic,
            patch("brain.agent.agentic._store_episode"),
        ):
            MockPlanner.return_value.plan.return_value = plan
            MockPlanner.return_value.input_tokens = 0
            MockPlanner.return_value.output_tokens = 0
            MockPlanner.return_value.total_tokens = 0
            MockCritic.return_value.critique.return_value = critique
            MockCritic.return_value.input_tokens = 0
            MockCritic.return_value.output_tokens = 0
            MockCritic.return_value.total_tokens = 0

            from brain.kernel.run_context import RunContext

            ctx = RunContext.create(agent_name="test")
            ctx.metadata["dry_run"] = True

            runtime = AgenticRuntime(provider="openai")
            runtime.run("goal", ctx)

        MockRouter.assert_called_once_with(override_provider="openai")


# ---------------------------------------------------------------------------
# CLI --provider validation and wiring
# ---------------------------------------------------------------------------


class TestCLIProviderOption:
    def test_valid_provider_accepted(self):
        from typer.testing import CliRunner

        from brain.cli import app
        from brain.tasks.model import AgenticRunRecord, Critique, Plan

        plan = Plan(goal="g", steps=[])
        critique = Critique(plan_id=plan.plan_id, passed=True)
        record = AgenticRunRecord(goal="g", plan=plan, critique=critique)

        runner = CliRunner()
        with patch("brain.agent.agentic.AgenticRuntime") as MockRT:
            MockRT.return_value.run.return_value = record
            with patch("brain.cli.agentic_cmd.get_event_log", return_value=SimpleNamespace()):
                result = runner.invoke(app, ["agentic", "run", "test goal", "--provider", "openai"])

        assert result.exit_code == 0
        _, init_kwargs = MockRT.call_args
        assert init_kwargs["provider"] == "openai"

    def test_invalid_provider_exits_nonzero(self):
        from typer.testing import CliRunner

        from brain.cli import app

        runner = CliRunner()
        result = runner.invoke(app, ["agentic", "run", "goal", "--provider", "badprovider"])
        assert result.exit_code != 0
        assert "badprovider" in result.output

    def test_no_provider_passes_none(self):
        from typer.testing import CliRunner

        from brain.cli import app
        from brain.tasks.model import AgenticRunRecord, Critique, Plan

        plan = Plan(goal="g", steps=[])
        critique = Critique(plan_id=plan.plan_id, passed=True)
        record = AgenticRunRecord(goal="g", plan=plan, critique=critique)

        runner = CliRunner()
        with patch("brain.agent.agentic.AgenticRuntime") as MockRT:
            MockRT.return_value.run.return_value = record
            with patch("brain.cli.agentic_cmd.get_event_log", return_value=SimpleNamespace()):
                result = runner.invoke(app, ["agentic", "run", "test goal"])

        assert result.exit_code == 0
        _, init_kwargs = MockRT.call_args
        assert init_kwargs["provider"] is None

    def test_commit_gate_passes_session_gate_to_runtime(self, tmp_path):
        from typer.testing import CliRunner

        from brain.agent.project_mode import bootstrap_project
        from brain.cli import app
        from brain.tasks.model import AgenticRunRecord, Critique, Plan

        bootstrap_project(tmp_path, name="demo", do_git_commit=False)
        plan = Plan(goal="g", steps=[])
        critique = Critique(plan_id=plan.plan_id, passed=True)
        record = AgenticRunRecord(goal="g", plan=plan, critique=critique)

        runner = CliRunner()
        with patch("brain.agent.agentic.AgenticRuntime") as MockRT:
            MockRT.return_value.run.return_value = record
            with patch(
                "brain.cli.agentic_cmd.get_settings",
                return_value=SimpleNamespace(shell_exec=SimpleNamespace(cwd_root=str(tmp_path))),
            ):
                with patch("brain.cli.agentic_cmd.get_event_log", return_value=SimpleNamespace()):
                    result = runner.invoke(app, ["agentic", "run", "test goal", "--commit-gate"])

        assert result.exit_code == 0
        _, init_kwargs = MockRT.call_args
        assert init_kwargs["commit_gate"] is not None
        assert str(init_kwargs["commit_gate_root"]) == str(tmp_path.resolve())
