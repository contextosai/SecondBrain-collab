from __future__ import annotations

from concurrent.futures import Future
from typing import Any

import brain.eval.prompt_runtime as prompt_runtime
from brain.providers.base import ProviderResult
from brain.travel.agents import SubAgentContext, SynthesisAgent


class _ImmediateExecutor:
    def submit(self, fn, *args):  # noqa: ANN001
        future: Future[None] = Future()
        future.set_result(fn(*args))
        return future


class _EventLogRecorder:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def log_event(self, **payload: Any) -> None:
        self.events.append(payload)


class _SequenceProvider:
    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def generate(self, messages, tools, **kwargs):  # noqa: ANN001
        self.calls.append({"messages": messages, "tools": tools, "kwargs": kwargs})
        return ProviderResult(text=self.responses.pop(0))


def test_synthesis_agent_uses_prompt_runtime_and_logs_judges(monkeypatch) -> None:
    monkeypatch.setattr(prompt_runtime, "_JUDGE_EXECUTOR", _ImmediateExecutor())
    event_log = _EventLogRecorder()
    provider = _SequenceProvider(
        [
            "Keep the Goa plan under INR 60,000 and prioritize the direct flight plus the best-value beach hotel.",  # noqa: E501
            "relevant\nThe summary addresses the traveler request.",
            "faithful\nThe summary is supported by the agent findings.",
        ]
    )
    agent = SynthesisAgent(llm=provider)
    ctx = SubAgentContext(
        query="plan a budget beach trip to Goa",
        origin="DEL",
        destination="GOI",
        budget=60000.0,
        event_log=event_log,
        prior_results={
            "intent_analyzer": {
                "data": {
                    "style_signals": ["budget", "beach"],
                    "complexity": "simple",
                }
            },
            "plan_combiner": {
                "reasoning": "Best plan costs INR 54,000 with a direct flight and a 4-star hotel.",
                "data": {"plans": [{"estimated_total": 54000}]},
            },
            "risk_assessor": {
                "reasoning": "Low weather and disruption risk for the selected dates.",
                "data": {"risk_assessments": [{"risk_level": "low"}]},
            },
        },
    )

    result = agent.execute(ctx)

    assert result.data["method"] == "llm"
    assert result.data["summary"].startswith("Keep the Goa plan")
    event_types = [event["event_type"] for event in event_log.events]
    assert "eval.response_relevance" in event_types
    assert "eval.response_faithfulness" in event_types
    assert any(
        event["inputs"]["generation_prompt_id"] == "travel.synthesizer.summary"
        for event in event_log.events
    )
