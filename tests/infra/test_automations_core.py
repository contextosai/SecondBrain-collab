from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from brain.automations.blueprints import (
    AutomationBlueprintPlanner,
    AutomationRuntimeKind,
    AutomationTriggerKind,
)
from brain.automations.engine import (
    AutomationContext,
    AutomationEngine,
    CodeAutomation,
    LLMAutomation,
)
from brain.automations.schedules import is_valid_schedule, next_schedule_time
from brain.providers.base import ProviderResult


class _ContextDB:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.rows = rows or []
        self.queries: list[tuple[str, int]] = []

    def search_context(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        self.queries.append((query, limit))
        return self.rows[:limit]


class _Provider:
    def __init__(self, text: str = "done") -> None:
        self.text = text
        self.messages: list[dict[str, Any]] = []

    def generate(self, **kwargs: Any) -> ProviderResult:
        self.messages = list(kwargs.get("messages") or [])
        return ProviderResult(text=self.text, input_tokens=12, output_tokens=4)


def test_shared_schedule_interval_and_cron_next_run() -> None:
    after = datetime(2026, 4, 14, 9, 0, tzinfo=timezone.utc)

    assert next_schedule_time("interval:60", after=after).isoformat() == (
        "2026-04-14T09:01:00+00:00"
    )
    assert next_schedule_time("cron:15 9 * * *", after=after).isoformat() == (
        "2026-04-14T09:15:00+00:00"
    )
    assert is_valid_schedule("cron:15 9 * * *") is True
    assert is_valid_schedule("cron:* * *") is False


def test_automation_engine_runs_typed_code_handler() -> None:
    db = _ContextDB([{"text": "one"}, {"text": "two"}])

    def handler(context: AutomationContext) -> dict[str, Any]:
        assert context.query == "inbox"
        return {"output": {"rows": len(context.rows), "source": context.metadata["source"]}}

    engine = AutomationEngine(
        db,
        handlers=[CodeAutomation("count_context", handler)],
        context_query="inbox",
        context_limit=1,
        metadata={"source": "test"},
    )

    results = engine.run_once()

    assert db.queries == [("inbox", 1)]
    assert engine.run_automations() == 1
    assert results[0].name == "count_context"
    assert results[0].output == {"rows": 1, "source": "test"}


def test_llm_automation_uses_injected_provider_without_default_network() -> None:
    provider = _Provider("summary text")
    db = _ContextDB([{"text": "context"}])
    engine = AutomationEngine(
        db,
        handlers=[
            LLMAutomation(
                "summarize",
                provider=provider,
                prompt="Summarize the context.",
            )
        ],
        context_query="context",
    )

    results = engine.run_once()

    assert results[0].output["text"] == "summary text"
    assert results[0].output["input_tokens"] == 12
    assert "Automation context JSON:" in provider.messages[1]["content"]


def test_blueprint_planner_recommends_runtime_and_governance() -> None:
    planner = AutomationBlueprintPlanner()

    blueprint = planner.plan(
        "Review inbox and create follow-up task",
        schedule="interval:3600",
        available_tool_ids=["vault_search", "decision_lookup"],
    )

    assert blueprint.recommended_runtime == AutomationRuntimeKind.WORKFLOW_AUTOMATION
    assert blueprint.triggers[0].kind == AutomationTriggerKind.SCHEDULE
    assert "llm" in blueprint.capabilities
    assert blueprint.steps[0].tool_ids == ["vault_search"]
    assert blueprint.metadata["planner"] == "deterministic"


def test_blueprint_planner_accepts_llm_blueprint_and_filters_tools() -> None:
    provider = _Provider(
        json.dumps(
            {
                "recommended_runtime": "session_automation",
                "capabilities": ["code", "llm", "tools"],
                "steps": [
                    {
                        "step_id": "s1",
                        "title": "Inspect",
                        "kind": "tool",
                        "description": "Inspect local state",
                        "tool_ids": ["vault_search", "unknown_tool"],
                    }
                ],
            }
        )
    )
    planner = AutomationBlueprintPlanner(llm_provider=provider)

    blueprint = planner.plan(
        "Inspect latest project status",
        trigger_kinds=["api"],
        available_tool_ids=["vault_search"],
    )

    assert blueprint.metadata["planner"] == "llm"
    assert blueprint.triggers[0].kind == AutomationTriggerKind.API
    assert blueprint.steps[0].tool_ids == ["vault_search"]
