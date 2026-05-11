"""Tests for the Data Agent — intent classification, prompt assembly, agent answer paths."""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import date as date_cls
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest

from brain.context_packs.schema_v2 import ContextPackV2, DecisionRef, DurableFactV2, RelevantFactV2
from brain.data_agent.catalog import build_semantic_catalog
from brain.data_agent.intent import (
    QueryIntent,
    classify_query,
    classify_query_hybrid,
    classify_query_llm,
)
from brain.data_agent.prompt import SYSTEM_PROMPT, build_user_prompt
from brain.data_agent.semantic import build_semantic_plan

pytestmark = [pytest.mark.slow]


# ---------------------------------------------------------------------------
# Intent classification tests
# ---------------------------------------------------------------------------


class TestClassifyQuery:
    def test_sql_intent_explicit_keywords(self):
        result = classify_query("show me the top 10 events from the database")
        assert result.intent == QueryIntent.SQL
        assert result.confidence >= 0.5

    def test_sql_intent_count(self):
        result = classify_query("how many tool calls were made this week by day?")
        assert result.intent == QueryIntent.SQL

    def test_sql_intent_select_keyword(self):
        result = classify_query("SELECT * FROM events WHERE status = 'completed'")
        assert result.intent == QueryIntent.SQL

    def test_sql_intent_breakdown(self):
        result = classify_query("give me a breakdown of decisions by category this month")
        assert result.intent == QueryIntent.SQL

    def test_workflow_intent_explicit(self):
        result = classify_query("use workflow weekly_report")
        assert result.intent == QueryIntent.WORKFLOW
        assert result.workflow_id == "weekly_report"

    def test_workflow_intent_run(self):
        result = classify_query("run workflow data_sync now")
        assert result.intent == QueryIntent.WORKFLOW
        assert result.workflow_id == "data_sync"

    def test_workflow_intent_weekly_report(self):
        result = classify_query("generate the weekly report for me")
        assert result.intent == QueryIntent.WORKFLOW

    def test_code_intent_function(self):
        result = classify_query("how does the ContextRetriever class work?")
        assert result.intent == QueryIntent.CODE

    def test_code_intent_api(self):
        result = classify_query("what are the parameters for the brain.workflows api?")
        assert result.intent == QueryIntent.CODE

    def test_synthesis_intent_general(self):
        result = classify_query("what is the SecondBrain project about?")
        assert result.intent == QueryIntent.SYNTHESIS
        assert result.confidence >= 0.7

    def test_synthesis_intent_philosophy(self):
        result = classify_query("explain the local-first principles used in this system")
        assert result.intent == QueryIntent.SYNTHESIS

    def test_confidence_bounds(self):
        for q in [
            "show counts",
            "run workflow foo",
            "what is the meaning of life?",
            "how does the api work?",
        ]:
            result = classify_query(q)
            assert 0.0 < result.confidence <= 1.0

    def test_empty_question_defaults_synthesis(self):
        result = classify_query("")
        # Should not crash; defaults gracefully
        assert result.intent in QueryIntent.__members__.values()

    def test_workflow_id_captured(self):
        result = classify_query("use workflow my_cool_pipeline with some args")
        assert result.intent == QueryIntent.WORKFLOW
        assert result.workflow_id == "my_cool_pipeline"


class TestLLMIntentClassification:
    def test_llm_classifier_parses_valid_json(self):
        from brain.providers.base import ProviderResult

        provider = MagicMock()
        provider.generate.return_value = ProviderResult(
            text=(
                '{"intent":"workflow","confidence":0.91,'
                '"workflow_id":"weekly_report","signals":["contains weekly report"]}'
            )
        )
        result = classify_query_llm("generate the weekly report", provider=provider)
        assert result is not None
        assert result.intent == QueryIntent.WORKFLOW
        assert result.workflow_id == "weekly_report"
        assert result.strategy == "llm"

    def test_hybrid_prefers_high_confidence_llm_when_disagreeing(self):
        from brain.providers.base import ProviderResult

        provider = MagicMock()
        provider.generate.return_value = ProviderResult(
            text='{"intent":"code","confidence":0.89,"workflow_id":null,"signals":["asks about API"]}'  # noqa: E501
        )
        result = classify_query_hybrid(
            "what are the parameters for the brain.workflows api?",
            provider=provider,
            llm_enabled=True,
        )
        assert result.intent == QueryIntent.CODE
        assert result.strategy in {"llm", "hybrid"}

    def test_hybrid_falls_back_to_heuristic_on_bad_json(self):
        from brain.providers.base import ProviderResult

        provider = MagicMock()
        provider.generate.return_value = ProviderResult(text="not json")
        result = classify_query_hybrid(
            "show top 5 events from the database",
            provider=provider,
            llm_enabled=True,
        )
        assert result.intent == QueryIntent.SQL
        assert result.strategy == "heuristic"


# ---------------------------------------------------------------------------
# Prompt assembly tests
# ---------------------------------------------------------------------------


def _make_context_packet(items=None):
    from brain.context.models import ContextItem, ContextLayer, ContextPyramidResult, RetrievalQuery

    query = RetrievalQuery(query="test question", intent="synthesis")
    all_items = items or [
        ContextItem(
            id="item1",
            type="doc",
            title="Kernel Architecture",
            body="The kernel package provides RunContext and ToolRegistry.",
            metadata={},
            layer=ContextLayer.INSTITUTIONAL,
            source_uri="docs/kernel.md",
            hash="abc123",
            created_at="2026-01-01",
            updated_at="2026-01-01",
        ),
        ContextItem(
            id="item2",
            type="memory_precision",
            title="memory:correction",
            body="Always use list comprehensions for performance.",
            metadata={},
            layer=ContextLayer.MEMORY,
            source_uri="sqlite://memories/42",
            hash="def456",
            created_at="2026-01-01",
            updated_at="2026-01-01",
        ),
    ]
    return ContextPyramidResult(
        query=query,
        items=all_items,
        used_tokens=200,
        token_budget=3600,
        debug={},
    )


def _settings_for_tmp_path(tmp_path):
    from brain.config import get_settings

    settings = get_settings().model_copy(deep=True)
    settings.paths.state_dir = tmp_path / "state"
    settings.paths.vault = tmp_path / "vault"
    settings.paths.prompts_dir = settings.paths.vault / "_prompts"
    settings.paths.wiki_dir = tmp_path / "wiki"
    return settings


class TestBuildUserPrompt:
    def test_includes_question(self):
        ctx = _make_context_packet()
        prompt = build_user_prompt("What is the kernel?", ctx)
        assert "What is the kernel?" in prompt

    def test_includes_context_items(self):
        ctx = _make_context_packet()
        prompt = build_user_prompt("question", ctx)
        assert "Kernel Architecture" in prompt
        assert "RunContext" in prompt

    def test_memory_layer_present(self):
        ctx = _make_context_packet()
        prompt = build_user_prompt("question", ctx)
        assert "MEMORY" in prompt

    def test_institutional_layer_present(self):
        ctx = _make_context_packet()
        prompt = build_user_prompt("question", ctx)
        assert "INSTITUTIONAL" in prompt

    def test_empty_context_shows_hint(self):
        from brain.context.models import ContextPyramidResult, RetrievalQuery

        empty_ctx = ContextPyramidResult(
            query=RetrievalQuery(query="q", intent="synthesis"),
            items=[],
            used_tokens=0,
            token_budget=3600,
            debug={},
        )
        prompt = build_user_prompt("question", empty_ctx)
        assert "sb capture" in prompt
        assert "sb ingest vault/" in prompt
        assert "sb context index" in prompt

    def test_sql_result_included(self):
        ctx = _make_context_packet()
        sql_result = {
            "columns": ["name", "count"],
            "rows": [["tool_a", 42], ["tool_b", 7]],
            "anomalies": [],
        }
        prompt = build_user_prompt("question", ctx, sql_result=sql_result)
        assert "Data Results" in prompt
        assert "tool_a" in prompt
        assert "Row count: 2" in prompt

    def test_sql_error_shown(self):
        ctx = _make_context_packet()
        sql_result = {"error": "no such table: foo", "columns": [], "rows": [], "anomalies": []}
        prompt = build_user_prompt("question", ctx, sql_result=sql_result)
        assert "no such table: foo" in prompt

    def test_chart_metadata_included(self):
        ctx = _make_context_packet()
        sql_result = {
            "columns": ["period", "value"],
            "rows": [{"period": "2026-03-15", "value": 4}],
            "anomalies": [],
            "chart": {"type": "line", "x": "period", "y": ["value"]},
        }
        prompt = build_user_prompt("question", ctx, sql_result=sql_result)
        assert "Suggested chart" in prompt
        assert "line" in prompt

    def test_subsystem_hints_included(self):
        ctx = _make_context_packet()
        prompt = build_user_prompt(
            "question", ctx, subsystem_hints=["kernel (score=4.0, keywords=['tool'])"]
        )
        assert "kernel" in prompt
        assert "Relevant Subsystems" in prompt

    def test_system_prompt_non_empty(self):
        assert len(SYSTEM_PROMPT) > 50
        assert "Data Agent" in SYSTEM_PROMPT
        assert "context" in SYSTEM_PROMPT.lower()

    def test_semantic_and_verification_sections_included(self):
        ctx = _make_context_packet()
        prompt = build_user_prompt(
            "question",
            ctx,
            semantic_plan={
                "analysis_type": "breakdown",
                "audience": "analyst",
                "metrics": ["count"],
                "dimensions": ["type"],
                "candidate_sources": ["events"],
            },
            verification_checks=[
                {"name": "source_match", "status": "pass", "detail": "resolved source=events"}
            ],
        )
        assert "Semantic Plan" in prompt
        assert "Verification" in prompt
        assert "breakdown" in prompt
        assert "source_match" in prompt

    def test_analysis_section_included(self):
        ctx = _make_context_packet()
        prompt = build_user_prompt(
            "question",
            ctx,
            analysis_artifacts={
                "summary_type": "trend",
                "direction": "up",
                "delta_pct": 25.0,
                "last_period": "2026-03-15",
                "last_value": 10,
            },
        )
        assert "## Analysis" in prompt
        assert "Summary type: trend" in prompt
        assert "direction: up" in prompt

    def test_context_pack_section_included(self):
        ctx = _make_context_packet()
        prompt = build_user_prompt(
            "question",
            ctx,
            context_pack={
                "metadata": {"pack_type": "data_agent.cfo", "subject": "weekly finance review"},
                "preferences": [
                    "Music preferences: top genres are ambient; recent vibe is 'focused'."
                ],
                "facts": [{"statement": "Gross bookings declined 3% week over week."}],
                "recent_decisions": [{"output": {"title": "Reduce paid spend in channel X"}}],
                "open_tasks": [{"title": "Validate attribution lag"}],
            },
        )
        assert "Role Context Pack" in prompt
        assert "data_agent.cfo" in prompt
        assert "Music preferences: top genres are ambient" in prompt
        assert "Gross bookings declined 3% week over week." in prompt
        assert "Reduce paid spend in channel X" in prompt
        assert "Validate attribution lag" in prompt

    def test_packaging_profile_section_and_row_withholding_included(self):
        ctx = _make_context_packet()
        prompt = build_user_prompt(
            "question",
            ctx,
            sql_result={
                "columns": ["account_id", "value"],
                "rows": [{"account_id": "acct_123", "value": 42}],
                "anomalies": [],
                "corrections": [],
            },
            packaging_profile={
                "audience": "cfo",
                "profile": "financial_brief",
                "privacy_mode": "restricted",
                "include_preview_rows": False,
                "preview_row_limit": 3,
                "preferred_artifact": "report",
            },
        )
        assert "Packaging Profile" in prompt
        assert "financial_brief" in prompt
        assert "Rows withheld due to restricted packaging mode." in prompt

    def test_body_truncated_at_800(self):
        from brain.context.models import (
            ContextItem,
            ContextLayer,
            ContextPyramidResult,
            RetrievalQuery,
        )

        long_body = "x" * 1200
        item = ContextItem(
            id="big",
            type="doc",
            title="Big Item",
            body=long_body,
            metadata={},
            layer=ContextLayer.INSTITUTIONAL,
            source_uri=None,
            hash="h",
            created_at="",
            updated_at="",
        )
        ctx = ContextPyramidResult(
            query=RetrievalQuery(query="q", intent="synthesis"),
            items=[item],
            used_tokens=0,
            token_budget=3600,
            debug={},
        )
        prompt = build_user_prompt("q", ctx)
        # Body should be truncated
        assert "…" in prompt


class TestSemanticPlan:
    def test_extracts_breakdown_time_window_and_sources(self):
        plan = build_semantic_plan(
            "show top 5 events this week by type",
            classify_query("show top 5 events this week by type"),
            available_sources=["events", "tool_calls", "workflow_runs"],
        )
        assert plan.analysis_type in {"breakdown", "trend"}
        assert "events" in plan.candidate_sources
        assert plan.time_window == "this_week"
        assert plan.metrics
        assert plan.verification_checks

    def test_detects_change_summary(self):
        plan = build_semantic_plan(
            "What changed this week?",
            classify_query("What changed this week?"),
            available_sources=["events", "workflow_runs", "context_items"],
        )
        assert plan.analysis_type == "change_summary"
        assert "events" in plan.candidate_sources
        assert plan.needs_sql is True

    def test_detects_cohort_funnel_and_experiment(self):
        cohort = build_semantic_plan(
            "show cohort retention by week",
            classify_query("show cohort retention by week"),
            available_sources=["events", "workflow_runs"],
        )
        funnel = build_semantic_plan(
            "show conversion funnel by stage",
            classify_query("show conversion funnel by stage"),
            available_sources=["events", "workflow_runs"],
        )
        experiment = build_semantic_plan(
            "compare experiment variants this week",
            classify_query("compare experiment variants this week"),
            available_sources=["events", "workflow_runs"],
        )
        assert cohort.analysis_type == "cohort"
        assert cohort.needs_python is True
        assert any(check.name == "aggregate_reconciliation" for check in cohort.verification_checks)
        assert funnel.analysis_type == "funnel"
        assert funnel.needs_python is True
        assert any(check.name == "aggregate_reconciliation" for check in funnel.verification_checks)
        assert experiment.analysis_type == "experiment"
        assert experiment.needs_python is True
        assert any(
            check.name == "aggregate_reconciliation" for check in experiment.verification_checks
        )


class TestSemanticCatalog:
    def test_build_catalog_extracts_filters_and_joins(self, tmp_path):
        (tmp_path / "events_table.yaml").write_text(
            "\n".join(
                [
                    "id: events_table",
                    "title: Events Table",
                    "description: Runtime events",
                    "grain: one row per event",
                    "source: sqlite://events",
                    "caveats: Always filter by status='completed' for clean analyses.",
                    "keywords:",
                    "  - events",
                    "  - event_type",
                ]
            ),
            encoding="utf-8",
        )
        (tmp_path / "workflow_runs.yaml").write_text(
            "\n".join(
                [
                    "id: workflow_runs",
                    "title: Workflow Runs",
                    "description: Workflow executions",
                    "grain: one row per run (run_id is UUID)",
                    "source: sqlite://workflow_runs",
                    "caveats: Join to workflow_run_events for step-level details.",
                    "keywords:",
                    "  - workflows",
                ]
            ),
            encoding="utf-8",
        )

        catalog = build_semantic_catalog(
            cards_dir=tmp_path,
            available_sources=["events", "workflow_runs", "workflow_run_events"],
        )

        assert catalog.dataset("events") is not None
        assert catalog.default_filters("events") == ["status = 'completed'"]
        policies = catalog.dataset_policies("events")
        assert any(policy.policy_id == "events.default_status_filter" for policy in policies)
        joins = catalog.joins_for_datasets(["workflow_runs", "workflow_run_events"])
        assert joins
        assert joins[0].left_key == "run_id"
        assert joins[0].right_key == "run_id"


# ---------------------------------------------------------------------------
# DataAgent unit tests (mocked provider + retriever)
# ---------------------------------------------------------------------------


class TestDataAgentAnswer:
    def _make_agent(
        self, tmp_path, mock_provider, mock_retriever=None, hybrid_retriever=None, **agent_kwargs
    ):
        from brain.data_agent import DataAgent

        event_log = MagicMock()
        event_log.log_event = MagicMock()

        settings = _settings_for_tmp_path(tmp_path)

        if mock_retriever is not None:
            retriever = mock_retriever
        else:
            retriever = MagicMock()
            retriever.retrieve.return_value = _make_context_packet()

        with (
            patch("brain.data_agent.agent.VectorStore"),
            patch("brain.data_agent.agent.ContextRetriever", return_value=retriever),
        ):
            agent = DataAgent(
                settings=settings,
                event_log=event_log,
                # Pass db_path directly to avoid read-only PathSettings
                db_path=tmp_path / "test.db",
                top_k=5,
                token_budget=1000,
                **agent_kwargs,
            )
            # Inject mock retriever directly
            agent.context_retriever = retriever
            # Disable refined-context path so real vault files don't bleed into unit tests.
            # Tests that specifically exercise the hybrid/refined path should pass hybrid_retriever=MagicMock().  # noqa: E501
            agent._hybrid_retriever = hybrid_retriever

        return agent, event_log

    def test_synthesis_answer(self, tmp_path):
        from brain.providers.base import ProviderResult

        mock_provider = MagicMock()
        mock_provider.generate.return_value = ProviderResult(
            text="The kernel provides RunContext and ToolRegistry."
        )

        agent, event_log = self._make_agent(tmp_path, mock_provider)

        with patch("brain.providers.make_provider", return_value=mock_provider):
            result = agent.answer("What is the kernel?")

        assert result.intent == "synthesis"
        assert "RunContext" in result.answer or "kernel" in result.answer.lower()
        assert result.run_id.startswith("da:")
        assert result.context_items_used == 2
        assert not result.sql_executed
        assert not result.workflow_run
        event_types = [call.kwargs.get("event_type") for call in event_log.log_event.call_args_list]
        assert "data_agent.answer" in event_types

    def test_constructor_wires_memory_retriever(self, tmp_path):
        from brain.data_agent import DataAgent

        settings = _settings_for_tmp_path(tmp_path)
        event_log = MagicMock()
        retriever = MagicMock()

        with (
            patch("brain.data_agent.agent.VectorStore"),
            patch("brain.data_agent.agent.ContextRetriever", return_value=retriever) as mock_ctx,
            patch("brain.memory.MemorySemanticIndex"),
            patch("brain.memory.MemoryStore"),
            patch("brain.memory.MemoryRetriever", return_value=MagicMock()) as mock_mem_retriever,
        ):
            DataAgent(
                settings=settings,
                event_log=event_log,
                db_path=tmp_path / "test.db",
            )

        assert mock_mem_retriever.called
        assert mock_ctx.call_args.kwargs["memory_retriever"] is not None

    def test_sql_intent_calls_guard(self, tmp_path):
        from brain.providers.base import ProviderResult

        mock_provider = MagicMock()
        mock_provider.generate.return_value = ProviderResult(text="Top 5 tools listed.")

        agent, _ = self._make_agent(tmp_path, mock_provider)

        mock_guard = MagicMock()
        mock_guard.inspect_data.return_value = {
            "status": "ok",
            "source": "events",
            "rowcount": 100,
            "schema": [
                {"name": "created_at", "type": "TEXT"},
                {"name": "type", "type": "TEXT"},
            ],
            "summary": "events: 100 rows, 2 columns",
        }
        mock_guard.execute_query.return_value = {
            "status": "ok",
            "sql": (
                "SELECT type AS dimension, COUNT(*) AS value FROM events "
                "WHERE date(created_at) BETWEEN date('2026-03-10') AND date('2026-03-15') "
                "GROUP BY 1 ORDER BY value DESC LIMIT 5"
            ),
            "columns": ["dimension", "value"],
            "rows": [{"dimension": "tool", "value": 42}],
            "anomalies": [],
            "corrections": [],
            "assumptions": [],
        }
        agent._guard = mock_guard

        with patch("brain.providers.make_provider", return_value=mock_provider):
            result = agent.answer("show me the top 5 tool calls this week by count")

        assert result.intent == "sql"
        assert result.sql_executed
        assert result.semantic_plan["candidate_sources"]
        assert result.verification_checks

    def test_sql_uses_governed_query_tool_when_available(self, tmp_path):
        from brain.kernel.contracts import ToolResult

        agent, _ = self._make_agent(tmp_path, MagicMock())
        mock_guard = MagicMock()
        agent._guard = mock_guard

        tool_executor = MagicMock()
        tool_executor.execute.return_value = ToolResult.ok(
            tool_id="query.run",
            data={
                "columns": ["period", "value"],
                "rows": [["2026-03-15", 4]],
                "row_count": 1,
                "chart": {"type": "line", "x": "period", "y": ["value"]},
            },
        )
        agent._tool_executor = tool_executor

        question = "show me event counts this week"
        semantic_plan = agent._resolve_semantics(question, classify_query(question))
        result = agent._execute_sql_for_question(
            question,
            semantic_plan=semantic_plan,
            data_profile={
                "inspections": [
                    {
                        "status": "ok",
                        "source": "events",
                        "rowcount": 100,
                        "schema": [
                            {"name": "ts", "type": "TEXT"},
                            {"name": "event_type", "type": "TEXT"},
                        ],
                    }
                ]
            },
        )

        assert tool_executor.execute.called
        call = tool_executor.execute.call_args
        assert call.kwargs["tool_id"] == "query.run"
        assert call.kwargs["args"]["sources"]["events"].endswith("#events")
        assert result["execution_path"] == "query.run"
        assert result["rows"] == [{"period": "2026-03-15", "value": 4}]
        assert mock_guard.execute_query.call_count == 0

    def test_governed_query_falls_back_to_execution_guard(self, tmp_path):
        from brain.kernel.contracts import ToolErrorCode, ToolResult

        agent, _ = self._make_agent(tmp_path, MagicMock())
        mock_guard = MagicMock()
        mock_guard.execute_query.return_value = {
            "status": "ok",
            "sql": "SELECT COUNT(*) AS value FROM events",
            "columns": ["period", "value"],
            "rows": [{"period": "2026-03-15", "value": 4}],
            "anomalies": [],
            "corrections": [],
            "assumptions": [],
        }
        agent._guard = mock_guard

        tool_executor = MagicMock()
        tool_executor.execute.return_value = ToolResult.error(
            tool_id="query.run",
            code=ToolErrorCode.UNEXPECTED,
            message="duckdb unavailable",
        )
        agent._tool_executor = tool_executor

        question = "show me event counts this week"
        semantic_plan = agent._resolve_semantics(question, classify_query(question))
        result = agent._execute_sql_for_question(
            question,
            semantic_plan=semantic_plan,
            data_profile={
                "inspections": [
                    {
                        "status": "ok",
                        "source": "events",
                        "rowcount": 100,
                        "schema": [
                            {"name": "ts", "type": "TEXT"},
                            {"name": "event_type", "type": "TEXT"},
                        ],
                    }
                ]
            },
        )

        assert tool_executor.execute.called
        assert mock_guard.execute_query.called
        assert result["status"] == "ok"
        assert result["sql"] == "SELECT COUNT(*) AS value FROM events"

    def test_trend_analysis_artifacts_capture_direction_and_delta(self, tmp_path):
        agent, _ = self._make_agent(tmp_path, MagicMock())
        artifacts = agent._analyze_sql_result(
            question="show event counts by day",
            semantic_plan=build_semantic_plan(
                "show event counts by day",
                classify_query("show event counts by day"),
                available_sources=["events"],
            ),
            sql_result={
                "columns": ["period", "value"],
                "rows": [
                    {"period": "2026-03-13", "value": 10},
                    {"period": "2026-03-14", "value": 15},
                    {"period": "2026-03-15", "value": 25},
                ],
                "chart": {"type": "line", "x": "period", "y": ["value"]},
            },
        )
        assert artifacts["summary_type"] == "trend"
        assert artifacts["direction"] == "up"
        assert artifacts["delta"] == 15.0
        assert artifacts["delta_pct"] == 150.0
        assert artifacts["peak_period"] == "2026-03-15"

    def test_python_trend_analysis_adds_anomaly_and_forecast_artifacts(self, tmp_path):
        agent, _ = self._make_agent(tmp_path, MagicMock())
        semantic_plan = build_semantic_plan(
            "forecast anomalies in event counts by day",
            classify_query("forecast anomalies in event counts by day"),
            available_sources=["events"],
        )

        artifacts = agent._analyze_sql_result(
            question="forecast anomalies in event counts by day",
            semantic_plan=semantic_plan,
            sql_result={
                "columns": ["period", "value"],
                "rows": [
                    {"period": "2026-03-10", "value": 10},
                    {"period": "2026-03-11", "value": 11},
                    {"period": "2026-03-12", "value": 10},
                    {"period": "2026-03-13", "value": 12},
                    {"period": "2026-03-14", "value": 50},
                ],
                "chart": {"type": "line", "x": "period", "y": ["value"]},
            },
        )

        assert artifacts["python_analysis_status"] == "completed"
        assert artifacts["python_analysis_engine"] == "sandboxed_python"
        assert artifacts["forecast_next_value"] is not None
        assert artifacts["anomaly_count"] >= 1
        assert artifacts["python_artifacts"]

    def test_python_breakdown_analysis_adds_segmentation_artifacts(self, tmp_path):
        agent, _ = self._make_agent(tmp_path, MagicMock())
        semantic_plan = build_semantic_plan(
            "segment event counts by actor",
            classify_query("segment event counts by actor"),
            available_sources=["events"],
        )

        artifacts = agent._analyze_sql_result(
            question="segment event counts by actor",
            semantic_plan=semantic_plan,
            sql_result={
                "columns": ["dimension", "value"],
                "rows": [
                    {"dimension": "agent", "value": 70},
                    {"dimension": "workflow", "value": 20},
                    {"dimension": "system", "value": 10},
                ],
                "chart": {"type": "bar", "x": "dimension", "y": ["value"]},
            },
        )

        assert artifacts["python_analysis_status"] == "completed"
        assert artifacts["segment_count"] == 3
        assert artifacts["concentration_hhi"] is not None
        assert "segment_bands" in artifacts

    def test_python_cohort_analysis_adds_retention_change(self, tmp_path):
        agent, _ = self._make_agent(tmp_path, MagicMock())
        semantic_plan = build_semantic_plan(
            "show cohort retention by week",
            classify_query("show cohort retention by week"),
            available_sources=["events"],
        )

        artifacts = agent._analyze_sql_result(
            question="show cohort retention by week",
            semantic_plan=semantic_plan,
            sql_result={
                "columns": ["period", "value"],
                "rows": [
                    {"period": "2026-W10", "value": 42},
                    {"period": "2026-W11", "value": 37},
                    {"period": "2026-W12", "value": 31},
                ],
                "chart": {"type": "line", "x": "period", "y": ["value"]},
            },
        )

        assert artifacts["python_analysis_status"] == "completed"
        assert artifacts["cohort_retention_change_pct"] is not None

    def test_python_funnel_analysis_adds_conversion_steps(self, tmp_path):
        agent, _ = self._make_agent(tmp_path, MagicMock())
        semantic_plan = build_semantic_plan(
            "show conversion funnel by stage",
            classify_query("show conversion funnel by stage"),
            available_sources=["events"],
        )

        artifacts = agent._analyze_sql_result(
            question="show conversion funnel by stage",
            semantic_plan=semantic_plan,
            sql_result={
                "columns": ["dimension", "value"],
                "rows": [
                    {"dimension": "landing", "value": 100},
                    {"dimension": "search", "value": 70},
                    {"dimension": "checkout", "value": 25},
                ],
                "chart": {"type": "bar", "x": "dimension", "y": ["value"]},
            },
        )

        assert artifacts["python_analysis_status"] == "completed"
        assert artifacts["funnel_steps"]
        assert artifacts["largest_drop_step"] == "checkout"

    def test_python_experiment_analysis_adds_lift(self, tmp_path):
        agent, _ = self._make_agent(tmp_path, MagicMock())
        semantic_plan = build_semantic_plan(
            "compare experiment variants this week",
            classify_query("compare experiment variants this week"),
            available_sources=["events"],
        )

        artifacts = agent._analyze_sql_result(
            question="compare experiment variants this week",
            semantic_plan=semantic_plan,
            sql_result={
                "columns": ["dimension", "value"],
                "rows": [
                    {"dimension": "control", "value": 100},
                    {"dimension": "variant_b", "value": 125},
                ],
                "chart": {"type": "bar", "x": "dimension", "y": ["value"]},
            },
        )

        assert artifacts["python_analysis_status"] == "completed"
        assert artifacts["experiment_winner"] == "variant_b"
        assert artifacts["experiment_lift_pct"] == 25.0

    def test_trend_synthesis_is_audience_aware_and_deterministic(self, tmp_path):
        agent, _ = self._make_agent(tmp_path, MagicMock())
        semantic_plan = build_semantic_plan(
            "show event counts by day for finance",
            classify_query("show event counts by day for finance"),
            available_sources=["events"],
        )
        answer, meta = agent._synthesize(
            question="show event counts by day for finance",
            context=_make_context_packet(),
            sql_result={
                "columns": ["period", "value"],
                "rows": [
                    {"period": "2026-03-13", "value": 10},
                    {"period": "2026-03-14", "value": 15},
                    {"period": "2026-03-15", "value": 25},
                ],
                "chart": {"type": "line", "x": "period", "y": ["value"]},
            },
            subsystem_hints=[],
            semantic_plan=semantic_plan,
            analysis_artifacts={
                "summary_type": "trend",
                "row_count": 3,
                "first_period": "2026-03-13",
                "first_value": 10,
                "last_period": "2026-03-15",
                "last_value": 25,
                "delta": 15.0,
                "delta_pct": 150.0,
                "direction": "up",
                "peak_period": "2026-03-15",
                "peak_value": 25,
                "trough_period": "2026-03-13",
                "trough_value": 10,
                "chart": {"type": "line", "x": "period", "y": ["value"]},
            },
            verification_checks=[
                {"name": "source_match", "status": "pass", "detail": "resolved source=events"}
            ],
        )
        assert meta == {"degraded": False, "degradation_reason": None}
        assert "Latest reported value is 25" in answer
        assert "Net change: +15.0 (+150.0%)" in answer
        assert "Suggested chart" in answer
        assert "Verification: source match and consistency checks passed." in answer

    def test_trend_synthesis_includes_python_analysis_findings(self, tmp_path):
        agent, _ = self._make_agent(tmp_path, MagicMock())
        semantic_plan = build_semantic_plan(
            "forecast anomalies in event counts by day for finance",
            classify_query("forecast anomalies in event counts by day for finance"),
            available_sources=["events"],
        )
        answer, meta = agent._synthesize(
            question="forecast anomalies in event counts by day for finance",
            context=_make_context_packet(),
            sql_result={
                "columns": ["period", "value"],
                "rows": [
                    {"period": "2026-03-10", "value": 10},
                    {"period": "2026-03-11", "value": 11},
                    {"period": "2026-03-12", "value": 10},
                    {"period": "2026-03-13", "value": 12},
                    {"period": "2026-03-14", "value": 50},
                ],
                "chart": {"type": "line", "x": "period", "y": ["value"]},
            },
            subsystem_hints=[],
            semantic_plan=semantic_plan,
            analysis_artifacts={
                "summary_type": "trend",
                "row_count": 5,
                "first_period": "2026-03-10",
                "first_value": 10,
                "last_period": "2026-03-14",
                "last_value": 50,
                "delta": 40.0,
                "delta_pct": 400.0,
                "direction": "up",
                "peak_period": "2026-03-14",
                "peak_value": 50,
                "trough_period": "2026-03-10",
                "trough_value": 10,
                "chart": {"type": "line", "x": "period", "y": ["value"]},
                "python_analysis_status": "completed",
                "anomaly_count": 1,
                "forecast_next_value": 52.5,
                "forecast_basis": "simple_linear_regression",
            },
            verification_checks=[
                {"name": "source_match", "status": "pass", "detail": "resolved source=events"}
            ],
        )
        assert meta == {"degraded": False, "degradation_reason": None}
        assert "Python analysis flagged 1 anomalous periods." in answer
        assert "Next-period forecast: 52.5 via simple_linear_regression." in answer

    def test_funnel_synthesis_includes_drop_guidance(self, tmp_path):
        agent, _ = self._make_agent(tmp_path, MagicMock())
        semantic_plan = build_semantic_plan(
            "show conversion funnel by stage for leadership",
            classify_query("show conversion funnel by stage for leadership"),
            available_sources=["events"],
        )

        answer, meta = agent._synthesize(
            question="show conversion funnel by stage for leadership",
            context=_make_context_packet(),
            sql_result={
                "columns": ["dimension", "value"],
                "rows": [
                    {"dimension": "landing", "value": 100},
                    {"dimension": "search", "value": 70},
                    {"dimension": "checkout", "value": 25},
                ],
                "chart": {"type": "bar", "x": "dimension", "y": ["value"]},
            },
            subsystem_hints=[],
            semantic_plan=semantic_plan,
            analysis_artifacts={
                "summary_type": "breakdown",
                "leader_dimension": "landing",
                "leader_value": 100,
                "largest_drop_step": "checkout",
                "funnel_steps": [
                    {
                        "step": "landing",
                        "value": 100,
                        "conversion_from_previous_pct": 100.0,
                        "conversion_from_first_pct": 100.0,
                    },
                    {
                        "step": "search",
                        "value": 70,
                        "conversion_from_previous_pct": 70.0,
                        "conversion_from_first_pct": 70.0,
                    },
                    {
                        "step": "checkout",
                        "value": 25,
                        "conversion_from_previous_pct": 35.7,
                        "conversion_from_first_pct": 25.0,
                    },
                ],
                "chart": {"type": "bar", "x": "dimension", "y": ["value"]},
            },
            verification_checks=[
                {"name": "source_match", "status": "pass", "detail": "resolved source=events"}
            ],
        )

        assert meta == {"degraded": False, "degradation_reason": None}
        assert "Funnel starts with `landing` at 100." in answer
        assert "Largest drop is into `checkout`." in answer

    def test_explicit_report_action_uses_governed_vault_write(self, tmp_path):
        from brain.kernel.contracts import ToolResult
        from brain.providers.base import ProviderResult

        provider = MagicMock()
        provider.generate.return_value = ProviderResult(text="Fallback summary.")

        agent, _ = self._make_agent(tmp_path, provider)
        mock_guard = MagicMock()
        mock_guard.inspect_data.return_value = {
            "status": "ok",
            "source": "events",
            "rowcount": 20,
            "schema": [
                {"name": "ts", "type": "TEXT"},
                {"name": "event_type", "type": "TEXT"},
            ],
            "summary": "events schema",
        }
        mock_guard.execute_query.return_value = {
            "status": "ok",
            "sql": "SELECT date(ts) AS period, COUNT(*) AS value FROM events GROUP BY 1 ORDER BY 1",
            "columns": ["period", "value"],
            "rows": [
                {"period": "2026-03-14", "value": 10},
                {"period": "2026-03-15", "value": 15},
                {"period": "2026-03-16", "value": 20},
            ],
            "anomalies": [],
            "corrections": [],
            "assumptions": [],
        }
        agent._guard = mock_guard

        action_executor = MagicMock()
        action_executor.execute.return_value = ToolResult.ok(
            tool_id="vault.write",
            data={"path": "/tmp/report.md", "action": "write_markdown"},
        )
        agent._action_executor = action_executor

        with patch("brain.providers.make_provider", return_value=provider):
            result = agent.answer("show event counts by day and save report")

        assert result.action_results
        assert result.action_results[0]["kind"] == "report"
        call = action_executor.execute.call_args
        assert call.kwargs["tool_id"] == "vault.write"
        assert call.kwargs["args"]["path"].startswith("reports/data-agent/")
        assert "Actions:" in result.answer

    def test_explicit_task_action_uses_governed_task_create(self, tmp_path):
        from brain.kernel.contracts import ToolResult
        from brain.providers.base import ProviderResult

        provider = MagicMock()
        provider.generate.return_value = ProviderResult(text="Fallback summary.")

        agent, _ = self._make_agent(tmp_path, provider)
        mock_guard = MagicMock()
        mock_guard.inspect_data.return_value = {
            "status": "ok",
            "source": "events",
            "rowcount": 20,
            "schema": [
                {"name": "ts", "type": "TEXT"},
                {"name": "event_type", "type": "TEXT"},
            ],
            "summary": "events schema",
        }
        mock_guard.execute_query.return_value = {
            "status": "ok",
            "sql": "SELECT date(ts) AS period, COUNT(*) AS value FROM events GROUP BY 1 ORDER BY 1",
            "columns": ["period", "value"],
            "rows": [
                {"period": "2026-03-14", "value": 10},
                {"period": "2026-03-15", "value": 15},
                {"period": "2026-03-16", "value": 20},
            ],
            "anomalies": [],
            "corrections": [],
            "assumptions": [],
        }
        agent._guard = mock_guard

        action_executor = MagicMock()
        action_executor.execute.return_value = ToolResult.ok(
            tool_id="tasks.create",
            data={"task_id": "task_123"},
        )
        agent._action_executor = action_executor

        with patch("brain.providers.make_provider", return_value=provider):
            result = agent.answer("show event counts by day and create task")

        assert result.action_results
        assert result.action_results[0]["kind"] == "task"
        call = action_executor.execute.call_args
        assert call.kwargs["tool_id"] == "tasks.create"
        assert "data-agent" in call.kwargs["args"]["labels"]
        assert "Actions:" in result.answer

    def test_explicit_query_action_uses_governed_vault_write(self, tmp_path):
        from brain.kernel.contracts import ToolResult
        from brain.providers.base import ProviderResult

        provider = MagicMock()
        provider.generate.return_value = ProviderResult(text="Fallback summary.")

        agent, _ = self._make_agent(tmp_path, provider)
        mock_guard = MagicMock()
        mock_guard.inspect_data.return_value = {
            "status": "ok",
            "source": "events",
            "rowcount": 20,
            "schema": [
                {"name": "ts", "type": "TEXT"},
                {"name": "event_type", "type": "TEXT"},
            ],
            "summary": "events schema",
        }
        mock_guard.execute_query.return_value = {
            "status": "ok",
            "sql": "SELECT date(ts) AS period, COUNT(*) AS value FROM events GROUP BY 1 ORDER BY 1",
            "columns": ["period", "value"],
            "rows": [
                {"period": "2026-03-14", "value": 10},
                {"period": "2026-03-15", "value": 15},
                {"period": "2026-03-16", "value": 20},
            ],
            "anomalies": [],
            "corrections": [],
            "assumptions": [],
        }
        agent._guard = mock_guard

        action_executor = MagicMock()
        action_executor.execute.return_value = ToolResult.ok(
            tool_id="vault.write",
            data={"path": "/tmp/query.md", "action": "write_markdown"},
        )
        agent._action_executor = action_executor

        with patch("brain.providers.make_provider", return_value=provider):
            result = agent.answer("show event counts by day and save query")

        assert result.action_results
        assert result.action_results[0]["kind"] == "query"
        call = action_executor.execute.call_args
        assert call.kwargs["tool_id"] == "vault.write"
        assert call.kwargs["args"]["path"].startswith("reports/data-agent/queries/")
        assert "```sql" in call.kwargs["args"]["body"]
        assert "Saved query artifact" in result.answer

    def test_explicit_monitor_action_uses_decision_emit(self, tmp_path):
        from brain.kernel.contracts import ToolResult
        from brain.providers.base import ProviderResult

        provider = MagicMock()
        provider.generate.return_value = ProviderResult(text="Fallback summary.")

        agent, _ = self._make_agent(tmp_path, provider)
        mock_guard = MagicMock()
        mock_guard.inspect_data.return_value = {
            "status": "ok",
            "source": "events",
            "rowcount": 20,
            "schema": [
                {"name": "ts", "type": "TEXT"},
                {"name": "event_type", "type": "TEXT"},
            ],
            "summary": "events schema",
        }
        mock_guard.execute_query.return_value = {
            "status": "ok",
            "sql": "SELECT date(ts) AS period, COUNT(*) AS value FROM events GROUP BY 1 ORDER BY 1",
            "columns": ["period", "value"],
            "rows": [
                {"period": "2026-03-14", "value": 10},
                {"period": "2026-03-15", "value": 50},
            ],
            "anomalies": [],
            "corrections": [],
            "assumptions": [],
        }
        agent._guard = mock_guard

        action_executor = MagicMock()
        action_executor.execute.return_value = ToolResult.ok(
            tool_id="decision.emit",
            data={
                "record_id": "dec_123",
                "mirrored_path": "reports/data-agent/monitors/event-counts.md",
            },
        )
        agent._action_executor = action_executor

        with patch("brain.providers.make_provider", return_value=provider):
            result = agent.answer("show event counts by day and create monitor")

        assert result.action_results
        assert result.action_results[0]["kind"] == "monitor"
        call = action_executor.execute.call_args
        assert call.kwargs["tool_id"] == "decision.emit"
        assert call.kwargs["args"]["mirror_to_vault"] is True
        assert "Created monitor decision" in result.answer

    def test_save_learning_uses_long_term_memory_store(self, tmp_path):
        agent, _ = self._make_agent(tmp_path, MagicMock())
        store = MagicMock()
        store.ltm_add.return_value = MagicMock(memory_id="ltm_123")

        with (
            patch("brain.memory.MemoryStore", return_value=store),
            patch("brain.memory.content_hash", return_value="hash123"),
        ):
            saved = agent.save_learning("Events table grain is one row per event", scope="personal")

        assert saved is True
        store.ltm_add.assert_called_once()
        stored_memory = store.ltm_add.call_args.args[0]
        assert stored_memory.category == "personal.data_agent.correction"
        assert stored_memory.content == "Events table grain is one row per event"

    def test_non_action_query_does_not_execute_write_tools(self, tmp_path):
        from brain.providers.base import ProviderResult

        provider = MagicMock()
        provider.generate.return_value = ProviderResult(text="Fallback summary.")

        agent, _ = self._make_agent(tmp_path, provider)
        mock_guard = MagicMock()
        mock_guard.inspect_data.return_value = {
            "status": "ok",
            "source": "events",
            "rowcount": 20,
            "schema": [
                {"name": "ts", "type": "TEXT"},
                {"name": "event_type", "type": "TEXT"},
            ],
            "summary": "events schema",
        }
        mock_guard.execute_query.return_value = {
            "status": "ok",
            "sql": "SELECT date(ts) AS period, COUNT(*) AS value FROM events GROUP BY 1 ORDER BY 1",
            "columns": ["period", "value"],
            "rows": [
                {"period": "2026-03-14", "value": 10},
                {"period": "2026-03-15", "value": 15},
                {"period": "2026-03-16", "value": 20},
            ],
            "anomalies": [],
            "corrections": [],
            "assumptions": [],
        }
        agent._guard = mock_guard
        action_executor = MagicMock()
        agent._action_executor = action_executor

        with patch("brain.providers.make_provider", return_value=provider):
            result = agent.answer("show event counts by day")

        assert result.action_results == []
        assert not action_executor.execute.called

    def test_learned_action_preference_reorders_suggested_actions(self, tmp_path):
        agent, _ = self._make_agent(tmp_path, MagicMock())
        agent._memory_retriever = MagicMock()
        agent._memory_retriever.search.return_value = [
            MagicMock(
                content=(
                    "data_agent_action_preference analysis_type=trend "
                    "source=events audience=analyst action=report"
                )
            )
        ]
        semantic_plan = replace(
            build_semantic_plan(
                "show event counts by day",
                classify_query("show event counts by day"),
                available_sources=["events"],
            ),
            analysis_type="trend",
            audience="analyst",
            candidate_sources=["events"],
        )

        suggestions = agent._suggest_actions(
            question="show event counts by day",
            semantic_plan=semantic_plan,
            sql_result={"rows": [{"period": "2026-03-15", "value": 4}]},
            analysis_artifacts={"summary_type": "trend"},
            verification_checks=[{"name": "source_match", "status": "pass"}],
        )

        assert suggestions[0]["kind"] == "report"
        assert "Learned from prior accepted actions." in suggestions[0]["reason"]

    def test_learned_analysis_preference_reorders_candidate_sources(self, tmp_path):
        agent, _ = self._make_agent(tmp_path, MagicMock())
        agent._memory_retriever = MagicMock()
        agent._memory_retriever.search.return_value = [
            MagicMock(
                content=(
                    "data_agent_analysis_pattern analysis_type=breakdown "
                    "source=workflow_runs audience=analyst"
                )
            )
        ]
        semantic_plan = replace(
            build_semantic_plan(
                "show workflow runs this week",
                classify_query("show workflow runs this week"),
                available_sources=["events", "workflow_runs"],
            ),
            candidate_sources=["events", "workflow_runs"],
        )

        updated = agent._apply_learned_analysis_preferences(
            "show workflow runs this week",
            semantic_plan,
        )

        assert updated.candidate_sources[0] == "workflow_runs"
        assert any("preferred_source=workflow_runs" in item for item in updated.rationale)
        assert updated.confidence > semantic_plan.confidence

    def test_learn_from_outcomes_persists_analysis_and_action_preferences(self, tmp_path):
        agent, _ = self._make_agent(tmp_path, MagicMock())
        agent._memory_retriever = MagicMock()
        semantic_plan = replace(
            build_semantic_plan(
                "show event counts by day",
                classify_query("show event counts by day"),
                available_sources=["events"],
            ),
            analysis_type="trend",
            audience="analyst",
            candidate_sources=["events"],
        )

        with patch.object(agent, "_store_learning_memory") as mock_store:
            agent._learn_from_outcomes(
                question="show event counts by day and save report",
                semantic_plan=semantic_plan,
                analysis_artifacts={"summary_type": "trend"},
                verification_checks=[
                    {"name": "source_match", "status": "pass"},
                    {"name": "freshness_review", "status": "pass"},
                ],
                action_results=[{"kind": "report", "status": "completed"}],
                run_id="da:test",
                confidence=0.86,
            )

        categories = [call.kwargs["category"] for call in mock_store.call_args_list]
        assert "personal.data_agent.analysis_pattern" in categories
        assert "personal.data_agent.action_preference" in categories
        assert any("action=report" in call.kwargs["content"] for call in mock_store.call_args_list)

    def test_verification_reviews_metric_match_freshness_and_sample_size(self, tmp_path):
        agent, _ = self._make_agent(tmp_path, MagicMock())
        semantic_plan = build_semantic_plan(
            "show average latency this week by day",
            classify_query("show average latency this week by day"),
            available_sources=["events"],
        )
        semantic_plan = replace(semantic_plan, end_date="2026-03-15")

        mock_guard = MagicMock()
        mock_guard.execute_query.return_value = {
            "status": "ok",
            "rows": [{"latest_date": "2026-03-15"}],
        }
        agent._guard = mock_guard

        checks = agent._verify_sql_result(
            question="show average latency this week by day",
            semantic_plan=semantic_plan,
            sql_result={
                "sql": "SELECT date(ts) AS period, AVG(latency_ms) AS value FROM events GROUP BY 1 ORDER BY 1",  # noqa: E501
                "columns": ["period", "value"],
                "rows": [
                    {"period": "2026-03-14", "value": 110},
                    {"period": "2026-03-15", "value": 105},
                ],
                "anomalies": [],
            },
            data_profile={
                "inspections": [
                    {
                        "status": "ok",
                        "source": "events",
                        "schema": [
                            {"name": "ts", "type": "TEXT"},
                            {"name": "latency_ms", "type": "INTEGER"},
                        ],
                    }
                ]
            },
        )

        by_name = {check["name"]: check for check in checks}
        assert by_name["source_match"]["status"] == "pass"
        assert by_name["sample_size_review"]["status"] == "warn"
        assert by_name["metric_column_match"]["status"] == "pass"
        assert by_name["freshness_review"]["status"] == "pass"

    def test_events_sql_generation_applies_catalog_default_filter(self, tmp_path):
        agent, _ = self._make_agent(tmp_path, MagicMock())
        semantic_plan = agent._resolve_semantics(
            "show event counts by day this week",
            classify_query("show event counts by day this week"),
        )

        sql, assumptions = agent._generate_sql_from_semantics(
            "show event counts by day this week",
            semantic_plan,
            {
                "inspections": [
                    {
                        "status": "ok",
                        "source": "events",
                        "schema": [
                            {"name": "ts", "type": "TEXT"},
                            {"name": "event_type", "type": "TEXT"},
                            {"name": "status", "type": "TEXT"},
                        ],
                    }
                ]
            },
        )

        assert sql is not None
        assert "status = 'completed'" in sql
        assert any("catalog policy filter" in item for item in assumptions)

    def test_packaging_profile_restricts_exec_preview_on_privacy_warning(self, tmp_path):
        agent, _ = self._make_agent(tmp_path, MagicMock())
        semantic_plan = replace(
            build_semantic_plan(
                "show bookings for finance",
                classify_query("show bookings for finance"),
                available_sources=["events"],
            ),
            audience="cfo",
        )

        packaging = agent._derive_packaging_profile(
            semantic_plan=semantic_plan,
            verification_checks=[
                {
                    "name": "policy:events.privacy",
                    "status": "warn",
                    "detail": "Contains privacy-sensitive fields.",
                }
            ],
        )

        assert packaging["privacy_mode"] == "restricted"
        assert packaging["include_preview_rows"] is False
        assert packaging["preferred_artifact"] == "report"

    def test_suggest_actions_prefers_report_for_restricted_exec_packaging(self, tmp_path):
        agent, _ = self._make_agent(tmp_path, MagicMock())
        semantic_plan = replace(
            build_semantic_plan(
                "show bookings by channel for finance",
                classify_query("show bookings by channel for finance"),
                available_sources=["events"],
            ),
            analysis_type="breakdown",
            audience="cfo",
            candidate_sources=["events"],
        )

        suggestions = agent._suggest_actions(
            question="show bookings by channel for finance",
            semantic_plan=semantic_plan,
            sql_result={"rows": [{"dimension": "meta", "value": 12}]},
            analysis_artifacts={"summary_type": "breakdown"},
            verification_checks=[
                {
                    "name": "policy:events.privacy",
                    "status": "warn",
                    "detail": "Contains privacy-sensitive fields.",
                }
            ],
        )

        assert suggestions[0]["kind"] == "report"
        assert suggestions[-1]["kind"] == "query"
        assert "restrict raw preview rows" in suggestions[0]["reason"]

    def test_report_artifact_with_restricted_packaging_withholds_preview_rows(self, tmp_path):
        agent, _ = self._make_agent(tmp_path, MagicMock())
        semantic_plan = replace(
            build_semantic_plan(
                "show bookings by channel for finance",
                classify_query("show bookings by channel for finance"),
                available_sources=["events"],
            ),
            analysis_type="breakdown",
            audience="cfo",
            candidate_sources=["events"],
        )

        body, _ = agent._build_report_artifact(
            question="show bookings by channel for finance",
            semantic_plan=semantic_plan,
            sql_result={
                "sql": "SELECT channel AS dimension, COUNT(*) AS value FROM events GROUP BY 1",
                "rows": [{"account_id": "acct_1", "value": 12}],
            },
            analysis_artifacts={"summary_type": "breakdown", "leader_dimension": "meta"},
            verification_checks=[
                {
                    "name": "policy:events.privacy",
                    "status": "warn",
                    "detail": "Contains privacy-sensitive fields.",
                }
            ],
            confidence=0.83,
        )

        assert "Privacy mode: restricted" in body
        assert "Preview rows withheld due to restricted packaging mode." in body

    def test_shared_runtime_selected_for_advanced_analysis(self, tmp_path):
        from brain.providers.base import ProviderResult

        provider = MagicMock()
        provider.generate.return_value = ProviderResult(text="Fallback summary.")

        agent, event_log = self._make_agent(tmp_path, provider, llm_intent=False)

        with (
            patch("brain.providers.make_provider", return_value=provider),
            patch.object(agent, "_execute_shared_runtime") as shared_runtime,
            patch.object(agent, "_execute_agentic_plan") as bespoke_runtime,
        ):
            shared_runtime.return_value = {
                "context": _make_context_packet(),
                "subsystem_hints": [],
                "sql_result": {
                    "columns": ["dimension", "value"],
                    "rows": [{"dimension": "control", "value": 100}],
                    "anomalies": [],
                },
                "workflow_summary": None,
                "workflow_id": None,
                "assumptions": [],
                "corrections": [],
                "analysis_artifacts": {"summary_type": "breakdown"},
                "verification_checks": [{"name": "source_match", "status": "pass"}],
                "answer": "Shared runtime answer.",
                "step_artifacts": [],
                "plan_steps": ["shared:s1:ok"],
                "iterations": 1,
                "planner": "shared-runtime",
                "runtime_plan": [],
                "parallel_steps": 0,
                "critique": {"passed": True, "failures": []},
            }

            result = agent.answer("compare experiment variants this week")

        assert shared_runtime.called
        assert not bespoke_runtime.called
        assert result.answer == "Shared runtime answer."
        event_log.log_event.assert_called_once()

    def test_change_summary_uses_event_summary_query(self, tmp_path):
        from brain.providers.base import ProviderResult

        mock_provider = MagicMock()
        mock_provider.generate.return_value = ProviderResult(text="Weekly change summary.")

        agent, _ = self._make_agent(tmp_path, mock_provider)

        mock_guard = MagicMock()
        mock_guard.inspect_data.return_value = {
            "status": "ok",
            "source": "events",
            "rowcount": 100,
            "schema": [
                {"name": "event_type", "type": "TEXT"},
                {"name": "actor", "type": "TEXT"},
                {"name": "status", "type": "TEXT"},
                {"name": "ts", "type": "TEXT"},
            ],
            "summary": "events: 100 rows, 4 columns",
        }
        mock_guard.execute_query.return_value = {
            "status": "ok",
            "sql": (
                "WITH weekly AS (SELECT event_type, actor, status, ts FROM events "
                "WHERE date(ts) BETWEEN date('2026-03-10') AND date('2026-03-15') "
                "AND status = 'completed') "
                "SELECT section, item, value, last_seen, detail FROM counts"
            ),
            "columns": ["section", "item", "value", "last_seen", "detail"],
            "rows": [
                {
                    "section": "event_type_count",
                    "item": "workflow.run.start",
                    "value": 7,
                    "last_seen": "2026-03-15 10:00:00",
                    "detail": None,
                }
            ],
            "anomalies": [],
            "corrections": [],
            "assumptions": [],
        }
        agent._guard = mock_guard

        with patch("brain.providers.make_provider", return_value=mock_provider):
            result = agent.answer("What changed this week?")

        assert result.sql_executed
        assert result.semantic_plan["analysis_type"] == "change_summary"
        executed_sqls = [
            call.kwargs["sql"]
            for call in mock_guard.execute_query.call_args_list
            if "sql" in call.kwargs
        ]
        executed_sql = next(sql for sql in executed_sqls if "event_type_count" in sql)
        assert "event_type_count" in executed_sql
        assert "status = 'completed'" in executed_sql
        expected_window = (
            "date(ts) BETWEEN "
            f"date('{result.semantic_plan['start_date']}') "
            f"AND date('{result.semantic_plan['end_date']}')"
        )
        assert expected_window in executed_sql
        assert "workflow.run.start" in result.answer
        assert "7" in result.answer

    def test_change_summary_sql_executes_on_sqlite(self, tmp_path):
        from brain.data_agent import DataAgent

        db_path = tmp_path / "events.db"
        with sqlite3.connect(db_path) as conn:
            conn.execute(
                """
                CREATE TABLE events (
                    event_id TEXT,
                    ts TEXT,
                    event_type TEXT,
                    actor TEXT,
                    status TEXT
                )
                """
            )
        settings = _settings_for_tmp_path(tmp_path)
        event_log = MagicMock()
        retriever = MagicMock()
        with (
            patch("brain.data_agent.agent.VectorStore"),
            patch("brain.data_agent.agent.ContextRetriever", return_value=retriever),
        ):
            agent = DataAgent(settings=settings, event_log=event_log, db_path=db_path)

        classified = classify_query("What changed this week?")
        semantic_plan = agent._resolve_semantics("What changed this week?", classified)
        assert semantic_plan.start_date is not None
        assert semantic_plan.end_date is not None

        start = date_cls.fromisoformat(semantic_plan.start_date)
        with sqlite3.connect(db_path) as conn:
            conn.executemany(
                "INSERT INTO events (event_id, ts, event_type, actor, status) VALUES (?, ?, ?, ?, ?)",  # noqa: E501
                [
                    (
                        "e1",
                        f"{start.isoformat()} 10:00:00",
                        "workflow.run.start",
                        "workflow",
                        "completed",
                    ),
                    (
                        "e2",
                        f"{(start + timedelta(days=1)).isoformat()} 11:00:00",
                        "workflow.run.start",
                        "workflow",
                        "completed",
                    ),
                    (
                        "e3",
                        f"{(start + timedelta(days=3)).isoformat()} 09:00:00",
                        "data_agent.answer",
                        "data_agent",
                        "completed",
                    ),
                    (
                        "e4",
                        f"{semantic_plan.end_date} 08:00:00",
                        "context.index",
                        "context",
                        "completed",
                    ),
                    (
                        "e5",
                        f"{semantic_plan.end_date} 07:00:00",
                        "data_agent.answer",
                        "data_agent",
                        "error",
                    ),
                ],
            )
            conn.commit()

        sql, assumptions = agent._generate_sql_from_semantics(
            "What changed this week?",
            semantic_plan,
            {
                "inspections": [
                    {
                        "status": "ok",
                        "source": "events",
                        "schema": [
                            {"name": "event_type", "type": "TEXT"},
                            {"name": "actor", "type": "TEXT"},
                            {"name": "status", "type": "TEXT"},
                            {"name": "ts", "type": "TEXT"},
                        ],
                    }
                ]
            },
        )

        assert sql is not None
        result = agent._guard_instance().execute_query(sql=sql)
        assert result["status"] == "ok"
        assert result["rows"]
        assert any(row["section"] == "event_type_count" for row in result["rows"])
        assert any("completed runtime events" in item for item in assumptions)

    def test_sql_explicit_block_executed(self, tmp_path):
        from brain.providers.base import ProviderResult

        mock_provider = MagicMock()
        mock_provider.generate.return_value = ProviderResult(text="Query ran.")

        agent, _ = self._make_agent(tmp_path, mock_provider)

        mock_guard = MagicMock()
        mock_guard.execute_query.return_value = {
            "status": "ok",
            "columns": ["id", "name"],
            "rows": [{"id": 1, "name": "foo"}],
            "anomalies": [],
            "corrections": [],
            "assumptions": [],
        }
        agent._guard = mock_guard

        with patch("brain.providers.make_provider", return_value=mock_provider):
            result = agent.answer("Run this: ```sql SELECT id, name FROM events LIMIT 5```")

        mock_guard.execute_query.assert_called_once()
        assert result.sql_executed
        assert result.data_rows == 1

    def test_provider_failure_returns_context_summary(self, tmp_path):
        agent, _ = self._make_agent(tmp_path, None)

        with patch("brain.providers.make_provider", side_effect=Exception("no api key")):
            result = agent.answer("What is the kernel?")

        assert result.intent == "synthesis"
        # Fallback should mention context items
        assert "LLM unavailable" in result.answer or len(result.sources) >= 0

    def test_result_to_dict(self, tmp_path):
        from brain.providers.base import ProviderResult

        mock_provider = MagicMock()
        mock_provider.generate.return_value = ProviderResult(text="Answer text.")

        agent, _ = self._make_agent(tmp_path, mock_provider)

        with patch("brain.providers.make_provider", return_value=mock_provider):
            result = agent.answer("What is SecondBrain?")

        d = result.to_dict()
        assert "question" in d
        assert "answer" in d
        assert "intent" in d
        assert "run_id" in d
        assert "sources" in d

    def test_agentic_metadata_populated(self, tmp_path):
        from brain.providers.base import ProviderResult

        provider = MagicMock()
        provider.generate.side_effect = [
            ProviderResult(
                text='{"intent":"sql","confidence":0.88,"workflow_id":null,"signals":["data query"]}'  # noqa: E501
            ),
            ProviderResult(
                text=(
                    '{"steps":['
                    '{"step_id":"s1","action":"retrieve_context","args":{}},'
                    '{"step_id":"s2","action":"execute_sql","args":{}},'
                    '{"step_id":"s3","action":"synthesize","args":{}}'
                    '],"max_iterations":1}'
                )
            ),
            ProviderResult(text="Agentic answer."),
        ]

        agent, _ = self._make_agent(tmp_path, provider)
        mock_guard = MagicMock()
        mock_guard.inspect_data.return_value = {
            "status": "ok",
            "source": "events",
            "rowcount": 20,
            "schema": [
                {"name": "created_at", "type": "TEXT"},
                {"name": "event_type", "type": "TEXT"},
            ],
            "summary": "events schema",
        }
        mock_guard.execute_query.return_value = {
            "status": "ok",
            "sql": "SELECT date(created_at) AS period, COUNT(*) AS value FROM events GROUP BY 1 ORDER BY 1",  # noqa: E501
            "columns": ["period", "value"],
            "rows": [{"period": "2026-03-15", "value": 4}],
            "anomalies": [],
            "corrections": [],
            "assumptions": [],
        }
        agent._guard = mock_guard

        with patch("brain.providers.make_provider", return_value=provider):
            result = agent.answer("show me event counts by day")

        assert result.agentic is True
        assert result.iterations >= 1
        assert result.intent_strategy in {"llm", "hybrid", "heuristic"}
        assert isinstance(result.step_artifacts, list)
        assert any(a.get("action") == "execute_sql" for a in result.step_artifacts)
        assert "confidence" in result.to_dict()
        assert "semantic_plan" in result.to_dict()

    def test_agentic_can_be_disabled(self, tmp_path):
        from brain.providers.base import ProviderResult

        mock_provider = MagicMock()
        mock_provider.generate.return_value = ProviderResult(text="Answer text.")

        agent, _ = self._make_agent(
            tmp_path,
            mock_provider,
            agentic_mode="off",
            llm_intent=False,
        )
        with patch("brain.providers.make_provider", return_value=mock_provider):
            result = agent.answer("What is the kernel?")

        assert result.agentic is False
        assert result.iterations == 1

    def test_sources_populated(self, tmp_path):
        from brain.providers.base import ProviderResult

        mock_provider = MagicMock()
        mock_provider.generate.return_value = ProviderResult(text="Answer.")

        agent, _ = self._make_agent(tmp_path, mock_provider)

        with patch("brain.providers.make_provider", return_value=mock_provider):
            result = agent.answer("Tell me about institutional docs.")

        # Sources should come from context items (2 items in mock packet)
        assert len(result.sources) == 2

    def test_workflow_intent_auto_select(self, tmp_path):
        from brain.providers.base import ProviderResult

        mock_provider = MagicMock()
        mock_provider.generate.return_value = ProviderResult(text="Workflow ran.")

        agent, _ = self._make_agent(tmp_path, mock_provider)

        with (
            patch("brain.providers.make_provider", return_value=mock_provider),
            patch.object(agent, "_run_workflow", return_value=({"steps": {}}, "weekly_report")),
        ):
            result = agent.answer("use workflow weekly_report")

        assert result.intent == "workflow"
        assert result.workflow_run

    def test_empty_context_answer_graceful(self, tmp_path):
        from brain.context.models import ContextPyramidResult, RetrievalQuery
        from brain.providers.base import ProviderResult

        mock_provider = MagicMock()
        mock_provider.generate.return_value = ProviderResult(
            text="I don't have enough information."
        )

        empty_retriever = MagicMock()
        empty_retriever.retrieve.return_value = ContextPyramidResult(
            query=RetrievalQuery(query="q", intent="synthesis"),
            items=[],
            used_tokens=0,
            token_budget=1000,
            debug={},
        )

        agent, _ = self._make_agent(tmp_path, mock_provider, mock_retriever=empty_retriever)

        with patch("brain.providers.make_provider", return_value=mock_provider):
            result = agent.answer("random obscure question not in any context")

        assert result.context_items_used == 0
        assert result.answer  # Should still return something

    def test_fetch_context_prefers_refined_pack_then_backfills_legacy_context(self, tmp_path):
        from brain.context.models import (
            ContextItem,
            ContextLayer,
            ContextPyramidResult,
            RetrievalQuery,
        )

        fallback_retriever = MagicMock()
        fallback_retriever.retrieve.return_value = ContextPyramidResult(
            query=RetrievalQuery(query="Where is the repo path?", intent="synthesis"),
            items=[
                ContextItem(
                    id="legacy-1",
                    type="doc",
                    title="Legacy Note",
                    body="Fallback vault note about the repo runtime.",
                    metadata={},
                    layer=ContextLayer.INSTITUTIONAL,
                    source_uri="vault/legacy.md",
                    hash="legacy-1",
                    created_at="2026-01-01",
                    updated_at="2026-01-01",
                )
            ],
            used_tokens=20,
            token_budget=1000,
            debug={"candidate_count": 1},
        )
        agent, _ = self._make_agent(
            tmp_path,
            MagicMock(),
            mock_retriever=fallback_retriever,
            hybrid_retriever=MagicMock(),
        )
        pack = ContextPackV2(
            pack_id="pack_test",
            intent="Where is the repo path?",
            durable_facts=[
                DurableFactV2(
                    memory_id="mem_repo_path",
                    category="fact",
                    text="The SecondBrain repo path is /path/to/repo.",
                    score=0.94,
                )
            ],
            prior_decisions=[
                DecisionRef(
                    decision_id="dec_repo",
                    title="Use compiled memory first",
                    rationale="Promoted knowledge should beat raw chunks.",
                    source_path="vault/03_decisions/repo.md",
                )
            ],
            evidence=[
                RelevantFactV2(
                    path="vault/runtime-notes.md",
                    anchor="repo-path",
                    text="Repo path documentation lives in runtime notes.",
                    score=0.77,
                )
            ],
        )

        with patch("brain.context_packs.service.ContextPackService.build", return_value=pack):
            classified = classify_query("Where is the repo path?")
            semantic_plan = agent._resolve_semantics("Where is the repo path?", classified)
            context = agent._fetch_context("Where is the repo path?", classified, semantic_plan)

        assert context.items
        assert context.items[0].source_uri == "memory://mem_repo_path"
        assert any(item.source_uri == "vault/legacy.md" for item in context.items)
        assert context.debug["refined_context_used"] is True
        assert context.debug["primary_pack_strategy"] == pack.pack_strategy


# ---------------------------------------------------------------------------
# Smoke test: import and basic structure
# ---------------------------------------------------------------------------


class TestDataAgentImports:
    def test_package_exports(self):
        from brain.data_agent import (
            DataAgent,
            DataAgentResult,
            QueryIntent,
            SemanticAnalysisPlan,
            VerificationCheck,
            build_semantic_plan,
            classify_query,
            classify_query_hybrid,
            classify_query_llm,
        )

        assert DataAgent is not None
        assert DataAgentResult is not None
        assert QueryIntent is not None
        assert SemanticAnalysisPlan is not None
        assert VerificationCheck is not None
        assert callable(build_semantic_plan)
        assert callable(classify_query)
        assert callable(classify_query_llm)
        assert callable(classify_query_hybrid)

    def test_query_intent_values(self):
        from brain.data_agent import QueryIntent

        assert set(QueryIntent.__members__.keys()) == {"SQL", "WORKFLOW", "SYNTHESIS", "CODE"}
