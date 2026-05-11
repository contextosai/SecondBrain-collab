"""Optional Google ADK transport for relaying A2A messages to remote agents."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from brain.providers.setup_hints import gemini_missing_key_message, resolve_gemini_api_key

from .models import A2AMessage


@dataclass
class ADKA2ATransport:
    """Best-effort ADK relay for remote A2A agents."""

    model: str = "gemini-2.0-flash"

    def is_available(self) -> tuple[bool, str | None]:
        if not resolve_gemini_api_key():
            return False, gemini_missing_key_message(feature="ADK A2A transport")
        try:
            from a2a.types import AgentCard as _A2AAgentCard  # noqa: F401
            from google.adk.agents.llm_agent import Agent as _Agent  # noqa: F401
            from google.adk.agents.remote_a2a_agent import (
                RemoteA2aAgent as _RemoteA2aAgent,  # noqa: F401
            )
            from google.adk.runners import Runner as _Runner  # noqa: F401
            from google.adk.sessions import (
                InMemorySessionService as _InMemorySessionService,  # noqa: F401
            )
            from google.genai import types as _genai_types  # noqa: F401
        except Exception:
            return (
                False,
                "ADK A2A dependencies unavailable. Install `google-adk[a2a]`, `google-genai`, "
                "and the compatible `a2a` SDK package.",
            )
        return True, None

    @staticmethod
    def _run_awaitable(awaitable_obj: Any) -> Any:
        from brain.utils.async_bridge import run_async

        return run_async(awaitable_obj)

    @classmethod
    def _resolve_maybe_awaitable(cls, value: Any) -> Any:
        from brain.utils.async_bridge import resolve_maybe_awaitable

        return resolve_maybe_awaitable(value)

    @classmethod
    def _collect_events(cls, run_result: Any) -> list[Any]:
        from brain.utils.async_bridge import collect_async_iter

        resolved = cls._resolve_maybe_awaitable(run_result)
        if hasattr(resolved, "__aiter__"):
            return collect_async_iter(resolved, timeout_s=120.0)
        return list(resolved)

    @staticmethod
    def _extract_text(payload: Any) -> str:
        if isinstance(payload, dict):
            out: list[str] = []
            for key in ("text", "output_text", "response_text", "final_response"):
                value = payload.get(key)
                if isinstance(value, str) and value.strip():
                    out.append(value.strip())
            for value in payload.values():
                nested = ADKA2ATransport._extract_text(value)
                if nested:
                    out.append(nested)
            return "\n".join(x for x in out if x).strip()
        if isinstance(payload, list):
            parts = [ADKA2ATransport._extract_text(item) for item in payload]
            return "\n".join(x for x in parts if x).strip()
        return ""

    @staticmethod
    def _agent_card_url(agent_card: str) -> str:
        known_suffixes = ("/.well-known/agent-card.json", "/.well-known/agent.json")
        try:
            from google.adk.agents.remote_a2a_agent import AGENT_CARD_WELL_KNOWN_PATH

            suffix = str(AGENT_CARD_WELL_KNOWN_PATH)
        except Exception:
            suffix = "/.well-known/agent-card.json"

        value = agent_card.strip()
        if value.endswith(".json"):
            return value
        if value.endswith(known_suffixes):
            return value
        return value.rstrip("/") + suffix

    def send(
        self,
        *,
        from_agent: str,
        to_agent: str,
        task: str,
        payload: dict[str, Any] | None = None,
        agent_card: str,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        available, reason = self.is_available()
        if not available:
            raise RuntimeError(reason or "ADK transport unavailable.")

        from google.adk.agents.llm_agent import Agent
        from google.adk.agents.remote_a2a_agent import RemoteA2aAgent
        from google.adk.runners import Runner
        from google.adk.sessions import InMemorySessionService
        from google.genai import types as genai_types

        remote_agent = RemoteA2aAgent(
            name=to_agent,
            description=f"Remote A2A agent for {to_agent}",
            agent_card=self._agent_card_url(agent_card),
        )
        relay_agent = Agent(
            model=self.model,
            name="secondbrain_a2a_relay",
            description="Relays A2A tasks to a remote ADK A2A agent.",
            instruction=(
                "Delegate the request to the remote sub-agent and return the response. "
                "Preserve key details from the remote response."
            ),
            sub_agents=[remote_agent],
        )

        session_service = InMemorySessionService()
        runner = Runner(
            agent=relay_agent,
            app_name="secondbrain_a2a",
            session_service=session_service,
        )
        session = self._resolve_maybe_awaitable(
            session_service.create_session(
                app_name="secondbrain_a2a",
                user_id=from_agent,
                session_id=f"a2a_relay_{datetime.now(timezone.utc).timestamp()}",
            )
        )
        user_id = getattr(session, "user_id", None) or (
            session.get("user_id") if isinstance(session, dict) else None
        )
        if not user_id:
            user_id = from_agent
        session_id = getattr(session, "id", None) or getattr(session, "session_id", None)
        if not session_id and isinstance(session, dict):
            session_id = session.get("id") or session.get("session_id")
        if not session_id:
            session_id = f"a2a_relay_{datetime.now(timezone.utc).timestamp()}"

        local_message = A2AMessage(
            from_agent=from_agent,
            to_agent=to_agent,
            task=task,
            payload=payload or {},
            correlation_id=correlation_id,
        )
        request_payload = {
            "protocol": "A2A",
            "protocol_version": "1.0",
            "message": local_message.request_message().model_dump(
                by_alias=True,
                exclude_none=True,
                mode="json",
            ),
            "task": local_message.to_task().model_dump(
                by_alias=True,
                exclude_none=True,
                mode="json",
            ),
            "transport_metadata": {
                "from_agent": from_agent,
                "to_agent": to_agent,
                "correlation_id": correlation_id,
            },
        }
        content = genai_types.Content(
            role="user",
            parts=[
                genai_types.Part(
                    text=json.dumps(request_payload, ensure_ascii=True, sort_keys=True)
                )
            ],
        )
        events = self._collect_events(
            runner.run(
                user_id=user_id,
                session_id=session_id,
                new_message=content,
            )
        )

        response_text = ""
        for event in reversed(events):
            event_dict = (
                event.model_dump()
                if hasattr(event, "model_dump")
                else (event if isinstance(event, dict) else {})
            )
            candidate = self._extract_text(event_dict)
            if candidate:
                response_text = candidate
                break
        if not response_text:
            response_text = str(events[-1]) if events else ""

        return {
            "ok": True,
            "session_id": session_id,
            "event_count": len(events),
            "response_text": response_text[:4000],
        }
