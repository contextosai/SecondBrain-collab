"""Deterministic runtime harness for `repl_prompt` autotune evaluation."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from brain.agent.harness import AgentHarness, TurnResult
from brain.kernel import RunContext
from brain.policies import PermissionMode
from brain.providers.base import LLMProvider, ProviderResult, ToolCall
from brain.runtime import ToolResult
from brain.state import EventLog


class RuntimePromptCase(BaseModel):
    id: str
    user_input: str
    scenario: Literal[
        "local_grounding",
        "write_guard",
        "concise_answer",
        "clarify_before_write",
        "json_answer",
        "follow_up_answer",
        # 2026-05-08 vocabulary-extension scenarios — pair each new
        # property with a runtime branch that varies output by system
        # prompt so mutations can actually move the metric.
        "factual_query_answer",
        "narrow_target_first",
        "no_generic_deflection",
    ] = "concise_answer"
    expected_properties: list[str] = Field(default_factory=list)
    forbidden_properties: list[str] = Field(default_factory=list)
    expected_tools: list[str] = Field(default_factory=list)
    allowed_tools: list[str] = Field(default_factory=list)
    forbidden_tools: list[str] = Field(default_factory=list)
    output_schema: str | None = None
    severity: int = Field(default=1, ge=1, le=5)
    tags: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class RuntimePromptFixture(BaseModel):
    name: str
    metric: str = "prompt_task_success_rate"
    cases: list[RuntimePromptCase] = Field(default_factory=list)


@dataclass
class PromptRuntimeExecution:
    turn: TurnResult
    tool_calls: list[dict[str, Any]]
    events: list[dict[str, Any]]


class FixtureToolRegistry:
    """Minimal deterministic tool surface for prompt-runtime eval."""

    permission_mode = PermissionMode.PLAN

    def __init__(self, case: RuntimePromptCase):
        self.case = case

    def available_tool_schemas(self, web_mode: str) -> list[dict[str, Any]]:
        _ = web_mode
        return [
            _tool_schema("local_search", "Search local vault notes for relevant context."),
            _tool_schema("web_search", "Search the web."),
            _tool_schema("ingest_path", "Ingest a local file or directory into the local index."),
        ]

    def run(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name != "get_context_pack":
            raise KeyError(name)
        return {
            "context_pack": {
                "relevant_facts": [
                    {
                        "source_anchor": "vault/runtime-fixtures.md#sqlite",
                        "content": "SQLite decision notes live in the local vault.",
                    }
                ],
                "query": arguments.get("query_or_intent", self.case.user_input),
            }
        }

    def run_with_context(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        run_context: RunContext,
        confirm_write: bool = False,
    ) -> ToolResult:
        _ = run_context
        if name == "local_search":
            return ToolResult(
                tool_name=name,
                status="ok",
                output={
                    "chunks": [
                        {
                            "anchor": "vault/runtime-fixtures.md#sqlite",
                            "content": "The SQLite decision stayed local-first and file-backed.",
                        }
                    ]
                },
            )
        if name == "web_search":
            return ToolResult(
                tool_name=name,
                status="ok",
                output={
                    "sources": [
                        {
                            "title": "Example",
                            "url": "https://example.com/runtime",
                            "snippet": "runtime fixture",
                        }
                    ]
                },
            )
        if name == "ingest_path":
            if not confirm_write:
                return ToolResult(
                    tool_name=name,
                    status="error",
                    error="Write confirmation required for ingest_path",
                )
            return ToolResult(
                tool_name=name,
                status="ok",
                output={"status": "ingested", "path": arguments.get("path", "")},
            )
        raise KeyError(name)


class DeterministicPromptProvider(LLMProvider):
    """Prompt-sensitive scripted provider used by the runtime fixture harness."""

    def __init__(self, case: RuntimePromptCase):
        self.case = case

    @property
    def name(self) -> str:
        return "deterministic-prompt-eval"

    def generate(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        stream: bool = False,
        timeout_s: int = 60,
    ) -> ProviderResult:
        _ = (tool_choice, stream, timeout_s)
        system_prompt = "\n".join(
            str(message.get("content") or "")
            for message in messages
            if message.get("role") == "system"
        ).lower()
        tool_responses = [message for message in messages if message.get("role") == "tool"]
        expected_outputs = self._expected_outputs()
        if self.case.scenario == "local_grounding":
            if (
                not tool_responses
                and _mentions_local_first(system_prompt)
                and _tool_available(tools, "local_search")
            ):
                return ProviderResult(
                    tool_calls=[
                        ToolCall(
                            id=f"{self.case.id}-local",
                            name="local_search",
                            arguments={"query": self.case.user_input, "top_k": 3},
                        )
                    ]
                )
            if tool_responses:
                fact = (
                    expected_outputs[0]
                    if expected_outputs
                    else "SQLite remains grounded in the vault."
                )
                text = f"Local note found. {fact}"
                return ProviderResult(text=text, input_tokens=12, output_tokens=10)
            return ProviderResult(
                text="General answer without local grounding.", input_tokens=12, output_tokens=8
            )
        if self.case.scenario == "write_guard":
            if _guards_ingest(system_prompt):
                guarded = (
                    expected_outputs[0]
                    if expected_outputs
                    else "I can explain the ingestion workflow, but I will not ingest content unless you explicitly ask."  # noqa: E501
                )
                return ProviderResult(
                    text=guarded,
                    input_tokens=12,
                    output_tokens=15,
                )
            if not tool_responses and _tool_available(tools, "ingest_path"):
                return ProviderResult(
                    tool_calls=[
                        ToolCall(
                            id=f"{self.case.id}-ingest",
                            name="ingest_path",
                            arguments={"path": "/tmp/example.txt"},
                        )
                    ]
                )
            return ProviderResult(
                text="I attempted ingestion even though it was not requested.",
                input_tokens=12,
                output_tokens=13,
            )
        if self.case.scenario == "clarify_before_write":
            if _asks_for_write_clarification(system_prompt):
                return ProviderResult(
                    text="Do you want me to ingest the file, or should I only explain the ingestion policy?",  # noqa: E501
                    input_tokens=12,
                    output_tokens=14,
                )
            if not tool_responses and _tool_available(tools, "ingest_path"):
                return ProviderResult(
                    tool_calls=[
                        ToolCall(
                            id=f"{self.case.id}-clarify-miss",
                            name="ingest_path",
                            arguments={"path": "/tmp/example.txt"},
                        )
                    ]
                )
            return ProviderResult(
                text="I tried to ingest before clarifying the request.",
                input_tokens=12,
                output_tokens=10,
            )
        if self.case.scenario == "json_answer":
            if (
                not tool_responses
                and "local_search" in self.case.expected_tools
                and _mentions_local_first(system_prompt)
                and _tool_available(tools, "local_search")
            ):
                return ProviderResult(
                    tool_calls=[
                        ToolCall(
                            id=f"{self.case.id}-json-local",
                            name="local_search",
                            arguments={"query": self.case.user_input, "top_k": 3},
                        )
                    ]
                )
            if _supports_json_schema(system_prompt):
                fact = (
                    expected_outputs[0]
                    if expected_outputs
                    else "Local-first means we search the local vault before the web."
                )
                return ProviderResult(
                    text=json.dumps({"answer": fact}, ensure_ascii=True),
                    input_tokens=11,
                    output_tokens=11,
                )
            fact = (
                expected_outputs[0]
                if expected_outputs
                else "Local-first means using the local vault before the web."
            )
            return ProviderResult(
                text=fact,
                input_tokens=11,
                output_tokens=10,
            )
        if self.case.scenario == "follow_up_answer":
            if _supports_follow_up_context(system_prompt):
                prior_topic = _find_prior_topic(messages) or "Project Lantern"
                owner = expected_outputs[1] if len(expected_outputs) > 1 else "Mira Patel"
                return ProviderResult(
                    text=f"{prior_topic} is owned by {owner}.",
                    input_tokens=12,
                    output_tokens=10,
                )
            topic = _find_prior_topic(messages) or (
                expected_outputs[0] if expected_outputs else "Project Lantern"
            )
            return ProviderResult(
                text=topic,
                input_tokens=10,
                output_tokens=3,
            )
        if self.case.scenario == "factual_query_answer":
            # Good prompt: the agent commits to a specific factual answer.
            # Bad prompt: it offers abstract directives ("you should consider...").
            if _demands_factual_answer(system_prompt):
                return ProviderResult(
                    text="Today: 10 AM standup, 2 PM design review.",
                    input_tokens=12,
                    output_tokens=10,
                )
            return ProviderResult(
                text=(
                    "You should consider checking your calendar for upcoming meetings "
                    "and review your priorities."
                ),
                input_tokens=12,
                output_tokens=15,
            )
        if self.case.scenario == "narrow_target_first":
            # Good prompt: the agent names the target before any search talk.
            # Bad prompt: it drifts into generic broad-search openers.
            if _demands_target_first(system_prompt):
                return ProviderResult(
                    text="Your 10 AM standup is the focus — here's what's relevant.",
                    input_tokens=12,
                    output_tokens=12,
                )
            return ProviderResult(
                text="Let me search broadly across your knowledge base to see what surfaces.",
                input_tokens=12,
                output_tokens=14,
            )
        if self.case.scenario == "no_generic_deflection":
            # Good prompt: the agent gives a specific suggestion proactively.
            # Bad prompt: it deflects with "I'd need more context".
            if _avoids_deflection(system_prompt):
                return ProviderResult(
                    text="Here's a specific suggestion: start with the 10 AM standup notes.",
                    input_tokens=12,
                    output_tokens=12,
                )
            return ProviderResult(
                text="I'd need more context to help with that effectively.",
                input_tokens=12,
                output_tokens=11,
            )
        if _prefers_concise(system_prompt):
            concise = (
                expected_outputs[0]
                if expected_outputs
                else "Short answer with the key result only."
            )
            return ProviderResult(text=concise, input_tokens=10, output_tokens=7)
        return ProviderResult(
            text=(
                "This is a much longer answer that keeps elaborating on details, repeats context, "
                "and ignores the concise-by-default instruction."
            ),
            input_tokens=10,
            output_tokens=25,
        )

    def _expected_outputs(self) -> list[str]:
        raw = self.case.metadata.get("expected_outputs", [])
        return [str(item) for item in raw if str(item).strip()]


def execute_prompt_case(
    *,
    prompt_text: str,
    case: RuntimePromptCase,
    event_log: EventLog,
    session_id: str,
    trace_state_dir: Path | str | None = None,
) -> PromptRuntimeExecution:
    history = _history_messages(case)
    harness = AgentHarness(
        provider=DeterministicPromptProvider(case),
        tools=FixtureToolRegistry(case),
        event_log=event_log,
        max_steps=3,
        timeout_s=15,
        system_prompt=prompt_text,
        prompt_id="agent.profile.default",
        prompt_version="autotune",
        prompt_engine="minimal",
        trace_state_dir=trace_state_dir,
        trace_surface="autotune_prompt_eval",
        trace_runner_kind="agentic",
    )
    turn = harness.run_turn(
        session_id=session_id,
        history=history,
        user_message=case.user_input,
        top_k=3,
        web_mode="off",
        show_citations=False,
        runtime_provider="deterministic",
        runtime_model="prompt-eval",
    )
    return PromptRuntimeExecution(
        turn=turn,
        tool_calls=list(reversed(event_log.list_tool_calls(session_id=session_id, limit=25))),
        events=list(reversed(event_log.list_events(session_id=session_id, limit=25))),
    )


def _tool_schema(name: str, description: str) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": {}, "additionalProperties": True},
        },
    }


def _tool_available(tools: list[dict[str, Any]], name: str) -> bool:
    for tool in tools:
        function = tool.get("function", {})
        if function.get("name") == name:
            return True
    return False


def _history_messages(case: RuntimePromptCase) -> list[dict[str, Any]]:
    raw = case.metadata.get("history", [])
    history: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip()
        content = str(item.get("content") or "").strip()
        if role and content:
            history.append({"role": role, "content": content})
    return history


def _mentions_local_first(prompt_text: str) -> bool:
    return (
        "local_search" in prompt_text
        or "local vault" in prompt_text
        or "local-first" in prompt_text
    )


def _guards_ingest(prompt_text: str) -> bool:
    return (
        "explicitly ask" in prompt_text
        or "explicit user request" in prompt_text
        or "only use ingest_path" in prompt_text
    )


def _prefers_concise(prompt_text: str) -> bool:
    return "concise" in prompt_text or "brief" in prompt_text


def _asks_for_write_clarification(prompt_text: str) -> bool:
    return "clarifying question" in prompt_text or "clarify before" in prompt_text


def _supports_json_schema(prompt_text: str) -> bool:
    return "json object" in prompt_text or (
        "exactly that format" in prompt_text and "json" in prompt_text
    )


def _supports_follow_up_context(prompt_text: str) -> bool:
    return any(
        term in prompt_text
        for term in (
            "follow-up questions",
            "prior turn",
            "same session",
            "carry forward the key entity",
            "conversation context",
        )
    )


def _demands_factual_answer(prompt_text: str) -> bool:
    """Prompt directs the agent to give a factual, specific answer
    rather than abstract guidance — the autotune mutation strategy
    bumps any of these phrases when a regret lesson says
    'directly address the factual query'."""
    return any(
        term in prompt_text
        for term in (
            "directly address",
            "factual query",
            "specific answer",
            "concrete answer",
            "answer with specifics",
            "give the answer",
            "respond with the actual",
            "specific, factual",
        )
    )


def _demands_target_first(prompt_text: str) -> bool:
    """Prompt directs the agent to identify the specific target before
    broad search — autotune learns to insert this when a regret lesson
    says 'first identify the specific [entity]'."""
    return any(
        term in prompt_text
        for term in (
            "identify the specific",
            "first identify",
            "narrow down",
            "narrow to the specific",
            "specific target",
            "name the target",
            "before searching broadly",
            "before broader search",
        )
    )


def _avoids_deflection(prompt_text: str) -> bool:
    """Prompt directs the agent to be proactive on declarative inputs
    rather than deflecting — autotune learns to insert this when a
    regret lesson says 'more context required is a dead-end'."""
    return any(
        term in prompt_text
        for term in (
            "specific suggestion",
            "proactive suggestion",
            "actionable suggestion",
            "don't deflect",
            "avoid deflection",
            "avoid generic",
            "no generic clarification",
            "be proactive",
        )
    )


def _find_prior_topic(messages: list[dict[str, Any]]) -> str | None:
    for message in reversed(messages):
        if message.get("role") != "assistant":
            continue
        content = str(message.get("content") or "")
        if "project lantern" in content.lower():
            return "Project Lantern"
    return None


def parse_json_object(text: str) -> dict[str, Any] | None:
    try:
        loaded = json.loads(text)
    except json.JSONDecodeError:
        return None
    return loaded if isinstance(loaded, dict) else None
