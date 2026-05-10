"""Demo runner for newly built agents.

AgentDemoRunner registers an agent with the A2A bus, sends a sample payload,
and optionally simulates a response using the agent's system prompt.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import AgentManifest
from .runtime import AgentRuntime


# ---------------------------------------------------------------------------
# Result container
# ---------------------------------------------------------------------------


@dataclass
class DemoResult:
    agent_name: str
    sample_payload: dict[str, Any]
    message_id: str | None
    demo_response: str | None
    error: str | None = None


# ---------------------------------------------------------------------------
# AgentDemoRunner
# ---------------------------------------------------------------------------


class AgentDemoRunner:
    """Runs a quick demo for a newly built agent via the A2A bus."""

    def __init__(
        self,
        *,
        db_path: Path,
        provider: Any | None = None,
        event_log: Any | None = None,
    ) -> None:
        self.db_path = db_path
        self._provider = provider
        self.event_log = event_log

    def run_demo(
        self,
        manifest: AgentManifest,
        *,
        prompt_contents: dict[str, str] | None = None,
    ) -> DemoResult:
        """Run a demo call for the agent and optionally simulate a response.

        Args:
            manifest: The manifest of the agent to demo.
            prompt_contents: Optional prompt file contents for LLM simulation.

        Returns:
            DemoResult with message_id, demo_response, and any error.
        """
        sample_payload = self._make_sample_payload(manifest)
        first_intent = (manifest.capabilities.intents or ["demo"])[0]

        message_id: str | None = None
        error: str | None = None

        try:
            runtime = AgentRuntime(
                db_path=self.db_path,
                from_agent_id="demo_runner",
                event_log=self.event_log,
            )
            call_result = runtime.call_agent(
                to_agent_id=manifest.id,
                intent=first_intent,
                payload=sample_payload,
            )
            message_id = call_result.message_id or None
            if call_result.status == "error":
                error = call_result.error
        except Exception as exc:
            error = str(exc)

        # Optional LLM simulation (never fatal)
        demo_response: str | None = None
        if prompt_contents is not None:
            system_prompt = prompt_contents.get("prompts/system.md", "")
            demo_response = self._simulate_response(system_prompt, sample_payload)

        return DemoResult(
            agent_name=manifest.name,
            sample_payload=sample_payload,
            message_id=message_id,
            demo_response=demo_response,
            error=error,
        )

    def _make_sample_payload(self, manifest: AgentManifest) -> dict[str, Any]:
        """Generate representative sample values from io_contract inputs."""
        inputs = manifest.capabilities.io_contract.inputs
        payload: dict[str, Any] = {}
        for field_name in inputs:
            lower = field_name.lower()
            if any(kw in lower for kw in ("id", "code", "key")):
                payload[field_name] = "DEMO-001"
            elif any(kw in lower for kw in ("count", "num", "amount", "qty", "quantity")):
                payload[field_name] = 1
            else:
                payload[field_name] = f"sample_{field_name}"
        return payload

    def _simulate_response(
        self,
        system_prompt: str,
        sample_payload: dict[str, Any],
    ) -> str | None:
        """Call the LLM with the agent's system prompt to simulate a response."""
        if self._provider is None:
            return None
        try:
            import json as _json

            messages = [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": (
                        f"Demo request payload:\n{_json.dumps(sample_payload, indent=2)}\n\n"
                        "Please respond as this agent would to this demo request."
                    ),
                },
            ]
            result = self._provider.generate(
                messages=messages,
                tools=[],
                tool_choice="auto",
                stream=False,
                timeout_s=60,
            )
            return str(getattr(result, "text", "") or "").strip() or None
        except Exception:
            return None
