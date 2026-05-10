"""Procedural memory: agent-trajectory capture as durable LTM rows.

Procedural memories differ from facts/preferences/habits in three ways:

1. They are not decomposed. The full trajectory is preserved as one
   markdown blob so a future agent can replay it.
2. They include errors and recoveries deliberately — that is the most
   useful information when an agent re-encounters the same task.
3. They are written by the agent that ran the task (one record per
   completed run), not synthesised from many sessions.

This module deliberately stays small. It does prompt → record. The
extracted record is stored as a normal LongTermMemory with
``category="procedural"``; existing retrieval, dedup, and lifecycle
machinery handles everything else.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from brain.eval.prompt_runtime import generate_with_prompt
from brain.memory.models import LongTermMemory
from brain.memory.store import MemoryStore, content_hash
from brain.prompts import PromptStore

_PROMPT_ID = "memory.procedural.extract"
_PROMPT_STORE = PromptStore(allow_overrides=False)

PROCEDURAL_CATEGORY = "procedural"


@dataclass(frozen=True)
class ProceduralMemoryResult:
    memory_id: str | None
    objective: str
    body: str
    outcome: str
    tools_used: list[str]
    entities: list[str]
    confidence: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "objective": self.objective,
            "body": self.body,
            "outcome": self.outcome,
            "tools_used": list(self.tools_used),
            "entities": list(self.entities),
            "confidence": self.confidence,
        }


class ProceduralMemoryExtractor:
    """Convert an agent message trajectory into a single procedural LTM row."""

    def __init__(
        self,
        store: MemoryStore,
        *,
        llm_provider: Any,
        llm_timeout_s: int = 45,
        event_log: Any | None = None,
    ):
        self.store = store
        self.llm_provider = llm_provider
        self.llm_timeout_s = max(5, int(llm_timeout_s))
        self.event_log = event_log if event_log is not None else getattr(store, "event_log", None)

    def capture(
        self,
        *,
        agent_name: str,
        messages: list[dict[str, Any]],
        session_id: str | None = None,
        trace_id: str | None = None,
        importance: float = 0.7,
        dry_run: bool = False,
    ) -> ProceduralMemoryResult:
        if self.llm_provider is None:
            raise ValueError("ProceduralMemoryExtractor requires an llm_provider")
        if not messages:
            raise ValueError("messages must be non-empty")

        messages_json = json.dumps(messages[-200:], ensure_ascii=True)
        runtime = generate_with_prompt(
            self.llm_provider,
            prompt_store=_PROMPT_STORE,
            prompt_id=_PROMPT_ID,
            variables={
                "agent_name": agent_name,
                "messages_json": messages_json,
            },
            tools=[],
            tool_choice="none",
            timeout_s=self.llm_timeout_s,
            request_text=f"procedural capture for {agent_name}",
            context_text=messages_json,
            callsite="memory.procedural",
            session_id=session_id,
            trace_id=trace_id,
            event_log=self.event_log,
        )

        text = str(getattr(runtime.result, "text", "") or "").strip()
        parsed = _parse_json_payload(text) or {}
        objective = str(parsed.get("objective") or "").strip()
        body = str(parsed.get("body") or "").strip()
        outcome = str(parsed.get("outcome") or "unknown").strip().lower()
        tools_used = [str(t) for t in (parsed.get("tools_used") or []) if str(t).strip()]
        entities = [str(e) for e in (parsed.get("entities") or []) if str(e).strip()]
        confidence = float(parsed.get("confidence") or 0.6)
        confidence = max(0.0, min(1.0, confidence))

        if not body:
            return ProceduralMemoryResult(
                memory_id=None,
                objective=objective,
                body="",
                outcome=outcome,
                tools_used=tools_used,
                entities=entities,
                confidence=confidence,
            )

        if dry_run:
            return ProceduralMemoryResult(
                memory_id=None,
                objective=objective,
                body=body,
                outcome=outcome,
                tools_used=tools_used,
                entities=entities,
                confidence=confidence,
            )

        memory = LongTermMemory(
            memory_id=f"ltm_{uuid4().hex}",
            status="active",
            category=PROCEDURAL_CATEGORY,
            content=body,
            content_hash=content_hash(body),
            importance=max(0.5, min(1.0, importance)),
            pinned=False,
            source_type="system_derived",
            source_episode_ids=[],
            entities=sorted(set(entities + tools_used)),
            metadata={
                "procedural": True,
                "agent": agent_name,
                "objective": objective,
                "outcome": outcome,
                "tools_used": tools_used,
                "confidence": confidence,
            },
        )
        created = self.store.ltm_add(memory, dedup=True)
        return ProceduralMemoryResult(
            memory_id=created.memory_id,
            objective=objective,
            body=body,
            outcome=outcome,
            tools_used=tools_used,
            entities=entities,
            confidence=confidence,
        )


def _parse_json_payload(text: str) -> dict[str, Any] | None:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        value = json.loads(cleaned)
        if isinstance(value, dict):
            return value
    except json.JSONDecodeError:
        pass
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        try:
            value = json.loads(cleaned[start : end + 1])
            if isinstance(value, dict):
                return value
        except json.JSONDecodeError:
            return None
    return None


__all__ = [
    "PROCEDURAL_CATEGORY",
    "ProceduralMemoryExtractor",
    "ProceduralMemoryResult",
]
