"""Extractor tests for rule-based memory capture."""

from __future__ import annotations

import json
from concurrent.futures import Future
from typing import Any

import brain.eval.prompt_runtime as prompt_runtime
from brain.memory import MemoryExtractor, MemoryStore
from brain.providers.base import ProviderResult

from tests.memory.helpers import memory_store


def _build_extractor() -> tuple[MemoryStore, MemoryExtractor]:
    store = memory_store()
    extractor = MemoryExtractor(store)
    return store, extractor


def test_extractor_captures_preference_and_events(test_env):
    _ = test_env
    store, extractor = _build_extractor()

    result = extractor.extract_turn(
        session_id="sess_e1",
        user_message="I prefer vegetarian food and always use pytest for tests in SecondBrain.",
        assistant_message="Understood. I will keep it concise.",
        tool_results=[{"tool_name": "local_search", "status": "ok", "latency_ms": 11}],
        turn_id="turn_1",
    )

    assert result.episode_id
    wm_rows = store.wm_list("sess_e1")
    types = {row.memory_type for row in wm_rows}
    assert "preference_signal" in types
    assert "intent" in types

    events = store.ee_list(result.episode_id)
    event_types = [event.event_type for event in events]
    assert event_types[0] == "user_query"
    assert "tool_use" in event_types
    assert event_types[-1] == "outcome"

    evidence = store.source_evidence_list(source_ref="chat:sess_e1:turn_1", limit=10)
    assert [row.role for row in evidence] == ["user", "assistant"]
    assert evidence[0].source_type == "chat_turn"
    assert store.ltm_list(limit=10) == []


def test_extractor_event_sequence_monotonic(test_env):
    _ = test_env
    store, extractor = _build_extractor()

    first = extractor.extract_turn(
        session_id="sess_e2",
        user_message="I hate verbose updates.",
        assistant_message="OK",
        turn_id="turn_1",
    )
    second = extractor.extract_turn(
        session_id="sess_e2",
        user_message="Don't use dark mode themes.",
        assistant_message="Will do",
        turn_id="turn_2",
    )

    assert first.episode_id == second.episode_id
    events = store.ee_list(first.episode_id)
    seq = [event.seq_no for event in events]
    assert seq == sorted(seq)
    assert len(seq) >= 4


def test_extractor_llm_path_writes_structured_memory_and_events(test_env):
    _ = test_env
    store = memory_store()

    class _FakeProvider:
        def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
            _ = (messages, tools, tool_choice, stream, timeout_s)
            payload = {
                "facts": [
                    {
                        "key": "repo_root",
                        "content": "Repo root is /opt/SecondBrain.",
                        "confidence": 0.93,
                        "entities": ["/opt/SecondBrain"],
                    }
                ],
                "preferences": [
                    {
                        "key": "output_style",
                        "content": "prefers: concise summaries",
                        "confidence": 0.9,
                        "entities": [],
                    }
                ],
                "habits": [
                    {
                        "key": "workflow",
                        "content": "Uses pytest for test validation.",
                        "confidence": 0.85,
                        "entities": ["pytest"],
                    }
                ],
                "entities": [
                    {"name": "SecondBrain", "type": "project", "confidence": 0.88},
                ],
                "decisions": [
                    {
                        "summary": "Use dry-run before memory maintenance.",
                        "detail": {"source": "llm"},
                    }
                ],
                "outcomes": [
                    {"summary": "Memory extraction completed.", "detail": {"source": "llm"}}
                ],
                "contradictions": [],
            }
            return ProviderResult(text=json.dumps(payload))

    extractor = MemoryExtractor(
        store,
        llm_provider=_FakeProvider(),
        llm_extraction=True,
    )
    result = extractor.extract_turn(
        session_id="sess_e3",
        user_message="Remember that the repo root is /opt/SecondBrain.",
        assistant_message="Done.",
        turn_id="turn_3",
    )

    wm_rows = store.wm_list("sess_e3")
    memory_types = {row.memory_type for row in wm_rows}
    assert "fact" in memory_types
    assert "preference_signal" in memory_types
    assert "habit" in memory_types
    assert "entity" in memory_types

    events = store.ee_list(result.episode_id)
    event_types = [event.event_type for event in events]
    assert "decision" in event_types
    assert event_types[-1] == "outcome"


class _PromptEventRecorder:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def log_event(self, **payload: Any) -> None:
        self.events.append(payload)


class _ImmediateExecutor:
    def submit(self, fn, *args):  # noqa: ANN001
        future: Future[None] = Future()
        future.set_result(fn(*args))
        return future


def test_extractor_llm_path_emits_prompt_judge_events(test_env, monkeypatch) -> None:
    _ = test_env
    store = memory_store()
    prompt_events = _PromptEventRecorder()
    monkeypatch.setattr(prompt_runtime, "_JUDGE_EXECUTOR", _ImmediateExecutor())

    payload = {
        "facts": [
            {"key": "repo_root", "content": "Repo root is /opt/SecondBrain.", "confidence": 0.9}
        ],
        "preferences": [],
        "habits": [],
        "entities": [],
        "decisions": [],
        "outcomes": [],
        "contradictions": [],
    }

    class _SimpleProvider:
        def __init__(self) -> None:
            self.responses = [
                json.dumps(payload),
                "relevant\nGrounded in the turn payload.",
                "faithful\nMatches the provided context.",
            ]

        def generate(self, messages, tools):  # noqa: ANN001
            _ = (messages, tools)
            return ProviderResult(text=self.responses.pop(0))

    extractor = MemoryExtractor(
        store,
        llm_provider=_SimpleProvider(),
        llm_extraction=True,
        event_log=prompt_events,
    )
    extractor.extract_turn(
        session_id="sess_e4",
        user_message="Remember that the repo root is /opt/SecondBrain.",
        assistant_message="Done.",
        turn_id="turn_4",
    )

    event_types = {event["event_type"] for event in prompt_events.events}
    assert "eval.response_relevance" in event_types
    assert "eval.response_faithfulness" in event_types


def test_extractor_lenient_json_parser_recovers_common_model_drift(test_env) -> None:
    _ = test_env
    _, extractor = _build_extractor()

    payload = extractor._parse_json_payload(
        """
        The extraction is:
        ```json
        {
          facts: [{'key': 'repo', 'content': 'Repo root is /opt/SecondBrain.',},],
          preferences: [],
          habits: [],
          entities: [{'name': 'SecondBrain', 'type': 'project', 'confidence': .9,},],
          decisions: [],
          outcomes: [],
          contradictions: [],
        ```
        """
    )

    assert payload is not None
    assert payload["facts"][0]["content"] == "Repo root is /opt/SecondBrain."
    assert payload["entities"][0]["name"] == "SecondBrain"
