from __future__ import annotations

import textwrap
from concurrent.futures import Future
from typing import Any

import brain.eval.prompt_runtime as prompt_runtime
from brain.eval import generate_with_prompt
from brain.prompts import PromptStore
from brain.providers.base import ProviderResult


class _EventLogRecorder:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def log_event(self, **payload: Any) -> None:
        self.events.append(payload)


class _RecordingExecutor:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, tuple[Any, ...]]] = []

    def submit(self, fn, *args):  # noqa: ANN001
        self.calls.append((fn, args))
        future: Future[None] = Future()
        future.set_result(None)
        return future


class _ImmediateExecutor:
    def submit(self, fn, *args):  # noqa: ANN001
        future: Future[None] = Future()
        future.set_result(fn(*args))
        return future


class _CompatProvider:
    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def generate(self, messages, tools):  # noqa: ANN001
        self.calls.append({"messages": messages, "tools": tools})
        return ProviderResult(text=self.responses.pop(0))


def _build_store(tmp_path) -> PromptStore:
    (tmp_path / "judge.yaml").write_text(
        textwrap.dedent(
            """\
            id: evaluator.response_relevance
            version: "1"
            kind: grader
            engine: minimal
            metadata:
              evaluator_name: response_relevance
              positive_label: relevant
              negative_label: irrelevant
            text: |
              Judge the answer.
              Request: {{request_text}}
              Response: {{response_text}}
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "judge_complete.yaml").write_text(
        textwrap.dedent(
            """\
            id: evaluator.response_completeness
            version: "1"
            kind: grader
            engine: minimal
            metadata:
              evaluator_name: response_completeness
              positive_label: complete
              negative_label: incomplete
            text: |
              Judge completeness.
              Request: {{request_text}}
              Response: {{response_text}}
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "judge_clear.yaml").write_text(
        textwrap.dedent(
            """\
            id: evaluator.response_clarity
            version: "1"
            kind: grader
            engine: minimal
            metadata:
              evaluator_name: response_clarity
              positive_label: clear
              negative_label: unclear
            text: |
              Judge clarity.
              Request: {{request_text}}
              Response: {{response_text}}
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "judge_faithful.yaml").write_text(
        textwrap.dedent(
            """\
            id: evaluator.response_faithfulness
            version: "1"
            kind: grader
            engine: minimal
            metadata:
              evaluator_name: response_faithfulness
              positive_label: faithful
              negative_label: hallucinated
            text: |
              Judge the answer with context.
              Context: {{context_text}}
              Response: {{response_text}}
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "app.yaml").write_text(
        textwrap.dedent(
            """\
            id: app.prompt
            version: "1"
            kind: text
            engine: minimal
            judges:
              - prompt: evaluator.response_relevance
                when_inputs_present: [request_text, response_text, rendered_prompt_text, callsite]
            text: "answer {{question}}"
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "contextual.yaml").write_text(
        textwrap.dedent(
            """\
            id: app.contextual
            version: "1"
            kind: text
            engine: minimal
            metadata:
              judge_policy: none
            judges:
              - prompt: evaluator.response_faithfulness
                when_inputs_present: [request_text, response_text, context_text, rendered_prompt_text, callsite]
            text: "answer {{question}}"
            """  # noqa: E501
        ),
        encoding="utf-8",
    )
    return PromptStore(specs_dir=tmp_path, allow_overrides=False)


def test_generate_with_prompt_accepts_simple_provider_signature(tmp_path, monkeypatch) -> None:
    store = _build_store(tmp_path)
    provider = _CompatProvider(["main answer"])
    executor = _RecordingExecutor()
    monkeypatch.setattr(prompt_runtime, "_JUDGE_EXECUTOR", executor)

    runtime = generate_with_prompt(
        provider,
        prompt_store=store,
        prompt_id="app.prompt",
        variables={"question": "Q"},
        tools=[],
        request_text="Q",
        callsite="test.prompt",
        event_log=_EventLogRecorder(),
    )

    assert runtime.result.text == "main answer"
    assert len(provider.calls) == 1
    assert len(executor.calls) == 3


def test_schedule_prompt_judges_skips_when_required_inputs_missing(tmp_path, monkeypatch) -> None:
    store = _build_store(tmp_path)
    provider = _CompatProvider(["main answer"])
    executor = _RecordingExecutor()
    monkeypatch.setattr(prompt_runtime, "_JUDGE_EXECUTOR", executor)

    generate_with_prompt(
        provider,
        prompt_store=store,
        prompt_id="app.contextual",
        variables={"question": "Q"},
        tools=[],
        request_text="Q",
        context_text="",
        callsite="test.prompt",
        event_log=_EventLogRecorder(),
    )

    assert executor.calls == []


def test_run_prompt_judge_logs_event_payload(tmp_path, monkeypatch) -> None:
    store = _build_store(tmp_path)
    provider = _CompatProvider(
        [
            "main answer",
            "relevant\nGrounded in the prompt.",
            "complete\nIt covers the full request.",
            "clear\nIt is direct and easy to follow.",
            "faithful\nIt stays within the provided facts.",
        ]
    )
    event_log = _EventLogRecorder()
    monkeypatch.setattr(prompt_runtime, "_JUDGE_EXECUTOR", _ImmediateExecutor())

    runtime = generate_with_prompt(
        provider,
        prompt_store=store,
        prompt_id="app.prompt",
        variables={"question": "Q"},
        tools=[],
        request_text="Q",
        context_text="facts",
        callsite="test.prompt",
        session_id="sess-1",
        trace_id="trace-1",
        event_log=event_log,
    )

    assert runtime.result.text == "main answer"
    assert len(event_log.events) == 4
    event_types = {event["event_type"] for event in event_log.events}
    assert event_types == {
        "eval.response_relevance",
        "eval.response_completeness",
        "eval.response_clarity",
        "eval.response_faithfulness",
    }
    for event in event_log.events:
        assert event["status"] == "completed"
        assert event["inputs"]["generation_prompt_id"] == "app.prompt"
        assert event["inputs"]["generation_prompt_render_hash"]
        assert event["inputs"]["judge_prompt_render_hash"]


def test_prompt_store_applies_default_judge_bundle(tmp_path) -> None:
    store = _build_store(tmp_path)

    template = store.get("app.prompt")

    assert [judge.prompt for judge in template.judges] == [
        "evaluator.response_relevance",
        "evaluator.response_completeness",
        "evaluator.response_clarity",
        "evaluator.response_faithfulness",
    ]
