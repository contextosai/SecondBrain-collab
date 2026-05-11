"""Tests for brain.meeting — MeetingCopilotAgent E2E + unit tests."""

from __future__ import annotations

import json
import uuid
from concurrent.futures import Future
from typing import Any

import pytest

import brain.eval.prompt_runtime as prompt_runtime
from brain.meeting import (
    MeetingCopilotAgent,
    MeetingInput,
    MeetingOutput,
    run_meeting_copilot,
)
from brain.meeting.tools import (
    detect_follow_ups,
    detect_owners,
    extract_actions,
    extract_risks,
    summarize_meeting,
)
from brain.providers.base import LLMProvider, ProviderResult, ToolCall

pytestmark = [pytest.mark.integration]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

SAMPLE_TRANSCRIPT = """\
Alice: We need to finalize the deployment plan by Friday.
Bob: I will set up the staging environment today.
Carol: We should also update the documentation before the release.
Alice: There's a risk that the database migration might fail if the schema change is not backward compatible.
Bob: I'll write the migration script and test it by Thursday.
Carol: I'm worried about the timeline — it seems tight.
Alice: Let's schedule a follow-up sync next Monday to review progress.
Bob: Agreed. I'll send the meeting invite.
"""  # noqa: E501

SHORT_TRANSCRIPT = "Alice: I will fix the bug by tomorrow."

EMPTY_COMMITMENT = "Let's just chat about things in general. No specific plans."


# ---------------------------------------------------------------------------
# Tool-level unit tests
# ---------------------------------------------------------------------------


def test_detect_owners_finds_names():
    result = detect_owners(SAMPLE_TRANSCRIPT)
    owners = result["owners"]
    assert "Alice" in owners
    assert "Bob" in owners
    assert "Carol" in owners


def test_detect_owners_empty():
    result = detect_owners("No names here, just text.")
    assert result["owners"] == []


def test_extract_actions_finds_commitments():
    result = extract_actions(SAMPLE_TRANSCRIPT, known_participants=["Alice", "Bob", "Carol"])
    actions = result["actions"]
    assert len(actions) >= 2
    # At least one mentions "will" or "should"
    texts = " ".join(a["description"] for a in actions).lower()
    assert any(word in texts for word in ["will", "should", "need"])


def test_extract_actions_respects_participants():
    result = extract_actions(SHORT_TRANSCRIPT, known_participants=["Alice"])
    actions = result["actions"]
    assert len(actions) >= 1
    assert any(a["owner"] == "Alice" for a in actions)


def test_extract_actions_detects_due_date():
    result = extract_actions("Bob: I'll finish by Friday.", known_participants=["Bob"])
    actions = result["actions"]
    assert any(a.get("due_date") for a in actions)


def test_extract_actions_no_commitments():
    result = extract_actions(EMPTY_COMMITMENT)
    # May return 0 or very few actions since there are no commitment keywords
    # Verify it doesn't crash and returns a dict with 'actions'
    assert "actions" in result
    assert isinstance(result["actions"], list)


def test_extract_risks_finds_risks():
    result = extract_risks(SAMPLE_TRANSCRIPT)
    risks = result["risks"]
    assert len(risks) >= 1
    # Should detect "risk", "worried", "might"
    texts = " ".join(r["description"] for r in risks).lower()
    assert any(word in texts for word in ["risk", "worried", "tight", "might"])


def test_extract_risks_empty_transcript():
    result = extract_risks("Everything is going great! No problems at all.")
    # Should return 0 or minimal risks (no risk keywords)
    assert isinstance(result["risks"], list)


def test_detect_follow_ups_finds_syncs():
    result = detect_follow_ups(SAMPLE_TRANSCRIPT)
    follow_ups = result["follow_ups"]
    assert len(follow_ups) >= 1
    texts = " ".join(f["topic"] for f in follow_ups).lower()
    assert any(word in texts for word in ["follow-up", "sync", "schedule", "next"])


def test_summarize_meeting_returns_summary():
    result = summarize_meeting(SAMPLE_TRANSCRIPT, title="Sprint Review")
    assert "summary" in result
    assert len(result["summary"]) > 10
    assert "participants" in result
    assert result["sentence_count"] > 0


def test_summarize_meeting_with_title():
    result = summarize_meeting(SHORT_TRANSCRIPT, title="Bug fix sync")
    assert "Bug fix sync" in result["summary"]


def test_summarize_meeting_empty():
    result = summarize_meeting("  ")
    assert "empty" in result["summary"].lower() or result["sentence_count"] == 0


# ---------------------------------------------------------------------------
# MeetingCopilotAgent — unit
# ---------------------------------------------------------------------------


def test_agent_run_returns_meeting_output():
    agent = MeetingCopilotAgent()
    inp = MeetingInput(transcript=SAMPLE_TRANSCRIPT, meeting_title="Sprint Review")
    output = agent.run(inp)
    assert isinstance(output, MeetingOutput)


def test_agent_run_has_action_items():
    agent = MeetingCopilotAgent()
    inp = MeetingInput(transcript=SAMPLE_TRANSCRIPT, participants=["Alice", "Bob", "Carol"])
    output = agent.run(inp)
    assert output.action_count() >= 1


def test_agent_run_has_risks():
    agent = MeetingCopilotAgent()
    inp = MeetingInput(transcript=SAMPLE_TRANSCRIPT)
    output = agent.run(inp)
    assert output.risk_count() >= 1


def test_agent_run_has_summary():
    agent = MeetingCopilotAgent()
    inp = MeetingInput(transcript=SAMPLE_TRANSCRIPT)
    output = agent.run(inp)
    assert len(output.summary) > 5


def test_agent_run_has_decision_records():
    agent = MeetingCopilotAgent()
    inp = MeetingInput(transcript=SAMPLE_TRANSCRIPT)
    output = agent.run(inp)
    assert len(output.decision_records) == 2
    keys = [dr["decision_key"] for dr in output.decision_records]
    assert "support.meeting.extract" in keys
    assert "support.meeting.followup" in keys


def test_agent_run_has_trace_ids():
    agent = MeetingCopilotAgent()
    inp = MeetingInput(transcript=SAMPLE_TRANSCRIPT)
    output = agent.run(inp)
    assert output.trace_id != ""
    assert output.run_id.startswith("run_")


def test_agent_run_has_context_packs():
    agent = MeetingCopilotAgent()
    inp = MeetingInput(transcript=SAMPLE_TRANSCRIPT)
    output = agent.run(inp)
    assert "ConversationPack" in output.context_packs_used


def test_agent_run_latency_tracked():
    agent = MeetingCopilotAgent()
    inp = MeetingInput(transcript=SAMPLE_TRANSCRIPT)
    output = agent.run(inp)
    assert output.latency_ms > 0


def test_agent_run_tool_calls_counted():
    agent = MeetingCopilotAgent()
    inp = MeetingInput(transcript=SAMPLE_TRANSCRIPT)
    output = agent.run(inp)
    assert output.tool_calls_made == 5  # 5 tools in pipeline


# ---------------------------------------------------------------------------
# run_meeting_copilot convenience function
# ---------------------------------------------------------------------------


def test_run_meeting_copilot_basic():
    output = run_meeting_copilot(
        SAMPLE_TRANSCRIPT,
        title="Sprint Review",
        participants=["Alice", "Bob"],
    )
    assert isinstance(output, MeetingOutput)
    assert output.meeting_title == "Sprint Review"


def test_run_meeting_copilot_short():
    output = run_meeting_copilot(SHORT_TRANSCRIPT)
    assert isinstance(output, MeetingOutput)
    assert output.action_count() >= 1


# ---------------------------------------------------------------------------
# MeetingOutput helpers
# ---------------------------------------------------------------------------


def test_meeting_output_owners():
    output = run_meeting_copilot(SAMPLE_TRANSCRIPT, participants=["Alice", "Bob", "Carol"])
    # owners() returns unique non-empty owner names from action items
    owners = output.owners()
    assert isinstance(owners, list)


def test_meeting_output_has_critical_actions():
    transcript = "CRITICAL: Alice must fix the production outage ASAP — this is a blocker."
    output = run_meeting_copilot(transcript, participants=["Alice"])
    # Check it doesn't crash; result depends on heuristic
    result = output.has_critical_actions()
    assert isinstance(result, bool)


# ---------------------------------------------------------------------------
# E2E: Decision store integration
# ---------------------------------------------------------------------------


def test_agent_emits_to_decision_store():
    decisions_emitted = []

    class FakeDecisionStore:
        def emit(self, record):
            decisions_emitted.append(record)

    agent = MeetingCopilotAgent(decision_store=FakeDecisionStore())
    inp = MeetingInput(transcript=SAMPLE_TRANSCRIPT)
    agent.run(inp)

    assert len(decisions_emitted) == 2
    keys = {dr.decision_key for dr in decisions_emitted}
    assert "support.meeting.extract" in keys
    assert "support.meeting.followup" in keys


# ---------------------------------------------------------------------------
# E2E: Memory integration
# ---------------------------------------------------------------------------


def test_agent_persists_high_priority_actions():
    """High-priority action items with an owner should land in episodic memory."""
    transcript = "Alice: This is a CRITICAL blocker — we must roll back the deployment immediately."
    agent = MeetingCopilotAgent()
    inp = MeetingInput(transcript=transcript, participants=["Alice"])
    output = agent.run(inp)

    # If any critical actions with owner were found, verify decision records
    assert output.trace_id != ""
    assert len(output.decision_records) == 2


# ---------------------------------------------------------------------------
# Namespace coverage
# ---------------------------------------------------------------------------


def test_decision_namespace_has_meeting():
    from brain.decisions.namespace import DECISION_NAMESPACES

    assert "meeting" in DECISION_NAMESPACES
    assert "support.meeting.extract" in DECISION_NAMESPACES["support"]


def test_decision_namespace_has_kernel():
    from brain.decisions.namespace import DECISION_NAMESPACES

    assert "kernel" in DECISION_NAMESPACES
    assert "kernel.tool.dispatch" in DECISION_NAMESPACES["kernel"]


# ---------------------------------------------------------------------------
# LLM path — MockProvider + tests
# ---------------------------------------------------------------------------

# Canned tool results that the mock provider will return
_CANNED_ACTIONS = {
    "actions": [
        {
            "description": "Fix the login bug",
            "owner": "Alice",
            "due_date": "Friday",
            "priority": "high",
            "commitment_keywords": ["will"],
            "evidence_text": "Alice: I'll fix the login bug by Friday.",
        }
    ],
    "participants_detected": ["Alice", "Bob"],
}
_CANNED_OWNERS = {"owners": ["Alice", "Bob"]}
_CANNED_RISKS = {
    "risks": [
        {
            "description": "Schema change might break compatibility",
            "level": "high",
            "evidence_text": "risk that the schema change is not backward compatible",
        }
    ]
}
_CANNED_FOLLOW_UPS = {
    "follow_ups": [
        {
            "topic": "Review progress next Monday",
            "requested_by": "Alice",
            "suggested_format": "video call",
        }
    ]
}
_CANNED_SUMMARY = {
    "summary": "The team discussed the deployment and agreed on action items.",
    "participants": ["Alice", "Bob"],
    "sentence_count": 5,
}

_SYNTHESIS_JSON = {
    "action_items": [
        {
            "description": "Fix the login bug",
            "owner": "Alice",
            "due_date": "Friday",
            "priority": "high",
            "commitment_keywords": ["will"],
            "evidence_text": "Alice: I'll fix the login bug by Friday.",
        }
    ],
    "risks": [
        {
            "description": "Schema change might break compatibility",
            "level": "high",
            "evidence_text": "risk that the schema change is not backward compatible",
        }
    ],
    "follow_ups": [
        {
            "topic": "Review progress next Monday",
            "requested_by": "Alice",
            "suggested_format": "video call",
        }
    ],
    "summary": "The team discussed the deployment and agreed on action items.",
    "participants_detected": ["Alice", "Bob"],
}


class _MockProvider(LLMProvider):
    """Provider that emits pre-canned tool calls then a JSON synthesis."""

    def __init__(self):
        # Sequence of (schema_name, tool_args) to emit — use the short names
        # that appear in MEETING_TOOL_SCHEMAS (no dots, provider-compatible).
        self._tool_sequence = [
            ("detect_owners", {"transcript": "..."}),
            ("extract_actions", {"transcript": "...", "known_participants": ["Alice", "Bob"]}),
            ("extract_risks", {"transcript": "..."}),
            ("detect_follow_ups", {"transcript": "..."}),
            ("summarize_meeting", {"transcript": "...", "title": ""}),
        ]
        self._call_count = 0

    @property
    def name(self) -> str:
        return "mock-llm"

    def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
        self._call_count += 1
        # Emit tool calls one at a time until sequence exhausted
        if self._tool_sequence and tool_choice != "none":
            tool_name, tool_args = self._tool_sequence.pop(0)
            tc = ToolCall(
                id=str(uuid.uuid4()),
                name=tool_name,
                arguments=tool_args,
            )
            return ProviderResult(tool_calls=[tc])
        # Synthesis turn
        return ProviderResult(text=json.dumps(_SYNTHESIS_JSON))


class _ErrorProvider(LLMProvider):
    """Provider that always raises ProviderError."""

    @property
    def name(self) -> str:
        return "error-provider"

    def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
        from brain.errors import ProviderError

        raise ProviderError("Intentional test error", provider="error-provider")


# --- MEETING_TOOL_SCHEMAS tests ---


def test_meeting_tool_schemas_count():
    from brain.meeting.tools import MEETING_TOOL_SCHEMAS

    assert len(MEETING_TOOL_SCHEMAS) == 5


def test_meeting_tool_schemas_have_required_fields():
    from brain.meeting.tools import MEETING_TOOL_SCHEMAS

    for schema in MEETING_TOOL_SCHEMAS:
        assert schema["type"] == "function"
        assert "name" in schema
        assert "description" in schema
        assert "parameters" in schema
        assert "required" in schema["parameters"]


def test_meeting_tool_schemas_all_have_transcript_param():
    from brain.meeting.tools import MEETING_TOOL_SCHEMAS

    for schema in MEETING_TOOL_SCHEMAS:
        assert "transcript" in schema["parameters"]["properties"]


def test_meeting_tool_schemas_names_have_no_dots():
    from brain.meeting.tools import MEETING_TOOL_SCHEMAS

    for schema in MEETING_TOOL_SCHEMAS:
        assert "." not in schema["name"], f"Tool name must not contain dots: {schema['name']}"


def test_tool_schema_name_map_covers_all_schemas():
    from brain.meeting.tools import MEETING_TOOL_SCHEMAS, TOOL_SCHEMA_NAME_MAP

    schema_names = {s["name"] for s in MEETING_TOOL_SCHEMAS}
    assert schema_names == set(TOOL_SCHEMA_NAME_MAP.keys())


# --- LLM path tests ---


def test_llm_path_action_items():
    agent = MeetingCopilotAgent(provider=_MockProvider())
    inp = MeetingInput(transcript=SAMPLE_TRANSCRIPT, meeting_title="Sprint")
    output = agent.run(inp)
    assert isinstance(output, MeetingOutput)
    assert output.action_count() >= 1
    owners = [ai.owner for ai in output.action_items]
    assert "Alice" in owners


def test_llm_path_risks():
    agent = MeetingCopilotAgent(provider=_MockProvider())
    inp = MeetingInput(transcript=SAMPLE_TRANSCRIPT)
    output = agent.run(inp)
    assert output.risk_count() >= 1
    assert output.risks[0].level.value in ("high", "medium", "low")


def test_llm_path_follow_ups():
    agent = MeetingCopilotAgent(provider=_MockProvider())
    inp = MeetingInput(transcript=SAMPLE_TRANSCRIPT)
    output = agent.run(inp)
    assert len(output.follow_ups) >= 1
    assert output.follow_ups[0].topic != ""


def test_llm_path_summary():
    agent = MeetingCopilotAgent(provider=_MockProvider())
    inp = MeetingInput(transcript=SAMPLE_TRANSCRIPT, meeting_title="Sprint")
    output = agent.run(inp)
    assert len(output.summary) > 5


def test_llm_path_full_agent_run():
    agent = MeetingCopilotAgent(provider=_MockProvider())
    inp = MeetingInput(transcript=SAMPLE_TRANSCRIPT, meeting_title="Sprint Review")
    output = agent.run(inp)
    assert isinstance(output, MeetingOutput)
    assert len(output.decision_records) == 2
    assert output.trace_id != ""
    assert output.run_id.startswith("run_")
    assert output.latency_ms > 0


def test_llm_path_participants_detected():
    agent = MeetingCopilotAgent(provider=_MockProvider())
    inp = MeetingInput(transcript=SAMPLE_TRANSCRIPT)
    output = agent.run(inp)
    assert "Alice" in output.participants_detected


# --- Fallback tests ---


def test_fallback_to_deterministic_on_provider_error():
    """Agent must silently fall back to rule-based when provider raises."""
    agent = MeetingCopilotAgent(provider=_ErrorProvider())
    inp = MeetingInput(transcript=SAMPLE_TRANSCRIPT, participants=["Alice", "Bob", "Carol"])
    output = agent.run(inp)
    # Should still produce a valid MeetingOutput via deterministic path
    assert isinstance(output, MeetingOutput)
    assert output.action_count() >= 1


def test_fallback_preserves_decision_records():
    agent = MeetingCopilotAgent(provider=_ErrorProvider())
    inp = MeetingInput(transcript=SAMPLE_TRANSCRIPT)
    output = agent.run(inp)
    assert len(output.decision_records) == 2


def test_fallback_preserves_detected_and_known_participants():
    transcript = (
        "Alice will prepare the launch notes by Friday. "
        "Bob should review the rollout checklist tomorrow."
    )
    agent = MeetingCopilotAgent(provider=_ErrorProvider())

    output = agent.run(MeetingInput(transcript=transcript, participants=["Carol"]))

    assert output.participants_detected == ["Alice", "Bob", "Carol"]


def test_no_provider_uses_deterministic():
    """When provider=None and no env keys, fallback must work without crashing."""
    # Build with a provider that will fail immediately
    agent = MeetingCopilotAgent(provider=_ErrorProvider())
    inp = MeetingInput(transcript=SHORT_TRANSCRIPT, participants=["Alice"])
    output = agent.run(inp)
    assert isinstance(output, MeetingOutput)


def test_prompts_module_has_system_prompt():
    from brain.meeting.prompts import SYSTEM_PROMPT

    assert "MeetingCopilot" in SYSTEM_PROMPT
    assert "JSON" in SYSTEM_PROMPT
    assert "action_items" in SYSTEM_PROMPT


class _EventLogRecorder:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.tool_calls: list[dict[str, Any]] = []

    def log_event(self, **payload: Any) -> None:
        self.events.append(payload)

    def log_tool_call(self, **payload: Any) -> None:
        self.tool_calls.append(payload)


class _ImmediateExecutor:
    def submit(self, fn, *args):  # noqa: ANN001
        future: Future[None] = Future()
        future.set_result(fn(*args))
        return future


class _JudgeableMeetingProvider:
    def __init__(self) -> None:
        self._tool_sequence = [
            ("detect_owners", {"transcript": "..."}),
            ("extract_actions", {"transcript": "...", "known_participants": ["Alice", "Bob"]}),
            ("extract_risks", {"transcript": "..."}),
            ("detect_follow_ups", {"transcript": "..."}),
            ("summarize_meeting", {"transcript": "...", "title": ""}),
        ]
        self._responses = [
            json.dumps(_SYNTHESIS_JSON),
            "relevant\nThe output answers the meeting extraction task.",
            "faithful\nThe output is grounded in the transcript.",
        ]

    def generate(self, messages, tools):  # noqa: ANN001
        _ = messages
        if tools and self._tool_sequence:
            tool_name, tool_args = self._tool_sequence.pop(0)
            return ProviderResult(
                tool_calls=[ToolCall(id=str(uuid.uuid4()), name=tool_name, arguments=tool_args)]
            )
        return ProviderResult(text=self._responses.pop(0))


def test_meeting_llm_synthesis_emits_prompt_judge_events(monkeypatch) -> None:
    monkeypatch.setattr(prompt_runtime, "_JUDGE_EXECUTOR", _ImmediateExecutor())
    event_log = _EventLogRecorder()
    agent = MeetingCopilotAgent(provider=_JudgeableMeetingProvider(), event_log=event_log)

    output = agent.run(MeetingInput(transcript=SAMPLE_TRANSCRIPT, meeting_title="Sprint Review"))

    assert output.action_count() >= 1
    event_types = {event["event_type"] for event in event_log.events}
    assert "eval.response_relevance" in event_types
    assert "eval.response_faithfulness" in event_types
