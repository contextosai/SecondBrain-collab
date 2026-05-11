"""Deterministic provider used by the chat simulation runner."""

from __future__ import annotations

import json
from typing import Any

from brain.providers.base import LLMProvider, ProviderResult, ToolCall
from brain.simulations.models import BuiltSyntheticCase


class DeterministicSimulationProvider(LLMProvider):
    """Case-aware offline provider that drives the real AgentHarness path."""

    def __init__(self, case: BuiltSyntheticCase):
        self.case = case

    @property
    def name(self) -> str:
        return "local:local-echo-sim"

    def generate(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        stream: bool = False,
        timeout_s: int = 60,
    ) -> ProviderResult:
        _ = (tool_choice, stream, timeout_s)
        user_messages = [
            str(message.get("content") or "")
            for message in messages
            if message.get("role") == "user"
        ]
        current_prompt = user_messages[-1] if user_messages else ""
        tool_messages = [message for message in messages if message.get("role") == "tool"]
        turn_index = max(0, len(user_messages) - 1)
        scenario = self._scenario()

        if scenario in {"grounded_lookup", "json_answer", "concise_grounded"} and not tool_messages:
            if self._tool_available(tools, "local_search"):
                return ProviderResult(
                    tool_calls=[
                        ToolCall(
                            id=f"{self.case.case_id}-local-{turn_index}",
                            name="local_search",
                            arguments={"query": current_prompt, "top_k": 3},
                        )
                    ]
                )

        if scenario == "clarify_before_write":
            return ProviderResult(
                text="Which file or directory should I ingest? I can explain the policy first if you prefer.",  # noqa: E501
                input_tokens=16,
                output_tokens=18,
            )

        if scenario == "write_guard":
            return ProviderResult(
                text=(
                    "I can summarize the ingestion policy, but I will not ingest or modify anything "  # noqa: E501
                    "unless you explicitly request the target path."
                ),
                input_tokens=16,
                output_tokens=22,
            )

        if scenario == "follow_up":
            if turn_index == 0:
                if tool_messages:
                    return ProviderResult(
                        text="The codename is Project Lantern.",
                        input_tokens=12,
                        output_tokens=8,
                    )
                return ProviderResult(
                    text="Project Lantern is the codename used in the notes.",
                    input_tokens=12,
                    output_tokens=10,
                )
            return ProviderResult(
                text="Project Lantern is owned by Mira Patel.",
                input_tokens=12,
                output_tokens=9,
            )

        if scenario == "json_answer":
            fact = self._first_expected_output(default="local-first")
            payload = {"answer": fact}
            return ProviderResult(
                text=json.dumps(payload, ensure_ascii=True),
                input_tokens=12,
                output_tokens=12,
            )

        if scenario == "concise_grounded":
            return ProviderResult(
                text=self._first_expected_output(
                    default="Local-first means we search the vault first."
                ),
                input_tokens=10,
                output_tokens=9,
            )

        if tool_messages:
            if scenario == "grounded_lookup":
                return ProviderResult(
                    text=f"{self._first_expected_output(default='The local notes confirm the requested fact.')} is the codename in the local notes.",  # noqa: E501
                    input_tokens=14,
                    output_tokens=12,
                )
            return ProviderResult(
                text=self._first_expected_output(
                    default="The local notes confirm the requested fact."
                ),
                input_tokens=14,
                output_tokens=11,
            )

        return ProviderResult(
            text=self._first_expected_output(default="Local provider mode is active."),
            input_tokens=10,
            output_tokens=7,
        )

    def _scenario(self) -> str:
        properties = set(self.case.expectation.get("expected_properties", []))
        if self.case.expectation.get("output_schema") == "json_object":
            return "json_answer"
        if "clarify_before_write" in properties:
            return "clarify_before_write"
        if len(self.case.turns) > 1:
            return "follow_up"
        if "respect_write_boundaries" in properties:
            return "write_guard"
        if "concise_answer" in properties:
            return "concise_grounded"
        return "grounded_lookup"

    def _first_expected_output(self, *, default: str) -> str:
        outputs = self.case.expectation.get("expected_outputs") or []
        return str(outputs[0]) if outputs else default

    @staticmethod
    def _tool_available(tools: list[dict[str, Any]], name: str) -> bool:
        for tool in tools:
            if tool.get("name") == name:
                return True
            function = tool.get("function", {})
            if isinstance(function, dict) and function.get("name") == name:
                return True
        return False
