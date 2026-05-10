from __future__ import annotations

from concurrent.futures import Future
from types import SimpleNamespace
from typing import Any

import brain.eval.prompt_runtime as prompt_runtime
from brain.antahkarana.prompting import complete_json_prompt
from brain.antahkarana.prompting import _parse_json_object
from brain.providers.base import ProviderResult


class _EventLogRecorder:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def log_event(self, **payload: Any) -> None:
        self.events.append(payload)


class _ImmediateExecutor:
    def submit(self, fn, *args):  # noqa: ANN001
        future: Future[None] = Future()
        future.set_result(fn(*args))
        return future


class _SimpleProvider:
    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def generate(self, messages, tools):  # noqa: ANN001
        self.calls.append({"messages": messages, "tools": tools})
        return ProviderResult(text=self.responses.pop(0))


def test_complete_json_prompt_uses_runtime_and_logs_judges(monkeypatch) -> None:
    monkeypatch.setattr(prompt_runtime, "_JUDGE_EXECUTOR", _ImmediateExecutor())
    event_log = _EventLogRecorder()
    provider = _SimpleProvider(
        [
            '{"resonates": false, "reason": "No matching regret."}',
            "relevant\nGrounded in action.",
            "complete\nIt resolves the requested JSON fields.",
            "clear\nIt is direct and easy to parse.",
        ]
    )
    ctx = SimpleNamespace(
        llm_provider=provider,
        event_log=event_log,
        session_id="sess-antahkarana",
        trace_id="trace-antahkarana",
    )

    invocation = complete_json_prompt(
        "antahkarana.viveka.karmic_resonance",
        variables={
            "action_text": "Send the summary email.",
            "regrets_json": "[]",
        },
        ctx=ctx,
    )

    assert invocation.response == {"resonates": False, "reason": "No matching regret."}
    assert invocation.raw_text
    assert provider.calls
    assert len(event_log.events) == 3
    assert {event["event_type"] for event in event_log.events} == {
        "eval.response_relevance",
        "eval.response_completeness",
        "eval.response_clarity",
    }


def test_parse_json_object_extracts_embedded_json() -> None:
    text = """Here is the result:

```json
{"strategy":"direct_answer","answer":"Focus on shipping.","confidence_adjustment":0.1}
```
"""

    parsed = _parse_json_object(text)

    assert parsed is not None
    assert parsed["strategy"] == "direct_answer"
    assert parsed["answer"] == "Focus on shipping."
