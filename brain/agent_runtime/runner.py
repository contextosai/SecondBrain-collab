"""Agent runtime loop for gateway sessions."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain.agent.prompt_hardening import sanitize_prompt_literal, untrusted_context_block
from brain.agent_runtime.prompt import PromptComposer, PromptContext
from brain.agent_runtime.tools import ToolContext, ToolRegistry
from brain.chat.session_store import SessionEvent, SessionStore
from brain.config import get_settings
from brain.memory import (
    LongTermMemory,
    MemoryPolicy,
    MemoryRetriever,
    MemorySemanticIndex,
    MemoryStore,
    content_hash,
)
from brain.providers import LLMProvider
from brain.runtime.quota import UsageBreakdown

logger = logging.getLogger(__name__)

TOOL_RESULT_PROMPT_MAX_CHARS = 800
TOOL_MESSAGE_MAX_CHARS = 12000
TOOL_PAYLOAD_MAX_STRING_CHARS = 3000
TOOL_PAYLOAD_MAX_ITEMS = 200
TOOL_PAYLOAD_MAX_KEYS = 80
TOOL_PAYLOAD_MAX_DEPTH = 4


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class AgentRuntimeConfig:
    max_steps: int = 6
    timeout_s: int = 60
    token_limit: int = 6000
    preserve_recent_events: int = 14
    recent_message_limit: int = 24


@dataclass(frozen=True)
class AgentRuntimeContext:
    agent_id: str
    session_id: str
    channel: str
    peer_id: str
    thread_id: str | None = None
    metadata: dict[str, Any] | None = None


@dataclass
class AgentTurnResult:
    assistant_text: str
    events: list[int]
    approval_request_id: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    cost_usd: float = 0.0
    usage_available: bool = True
    degraded: bool = False
    degradation_reason: str | None = None
    provider_failures: list[dict[str, str]] | None = None


@dataclass(frozen=True)
class _CompactionState:
    summary_text: str
    prompt_events: list[SessionEvent]
    summary_event_id: int | None
    covered_until_event_id: int
    active_events_count: int
    active_events_token_estimate: int
    compaction_triggered: bool


class RuntimeMemory:
    """Memory helper exposing save/search APIs for runtime use."""

    def __init__(self, db_path: Path):
        settings = get_settings()
        semantic_index = MemorySemanticIndex(
            db_path.parent / "chroma" / "memory",
            model_name=settings.retrieval.embedding_model,
            fallback_model_names=list(settings.retrieval.embedding_fallback_models),
        )
        self.store = MemoryStore(db_path, semantic_index=semantic_index)
        self.retriever = MemoryRetriever(
            self.store,
            policy=MemoryPolicy(settings.memory),
            semantic_index=semantic_index,
            token_budget=800,
            topk_semantic=20,
            topk_fts=20,
        )
        self.markdown_root = Path.home() / ".secondbrain" / "memory"

    def save(
        self,
        *,
        key: str,
        content: str,
        tags: list[str] | None = None,
        source_session_id: str,
        ts: str | None = None,
    ) -> str:
        memory_id = key.strip() or f"mem_{datetime.now(timezone.utc).timestamp()}"
        record = LongTermMemory(
            memory_id=memory_id,
            status="active",
            category="gateway",
            content=content,
            content_hash=content_hash(content),
            importance=0.6,
            source_type="gateway_runtime",
            entities=tags or [],
            metadata={"source_session_id": source_session_id, "saved_at": ts or _utc_now()},
        )
        stored = self.store.ltm_add(record, dedup=True)
        self.markdown_root.mkdir(parents=True, exist_ok=True)
        safe_name = (
            "".join(ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in key).strip("_")
            or "memory"
        )
        md_path = self.markdown_root / f"{safe_name}.md"
        md_path.write_text(
            f"# {stored.memory_id}\n\n{stored.content}\n\nSaved: {stored.updated_at or _utc_now()}\n",  # noqa: E501
            encoding="utf-8",
        )
        return stored.memory_id

    def search(self, query: str, top_k: int = 5) -> list[str]:
        rows = self.retriever.search(query, top_k=top_k)
        return [row.content for row in rows]


class IntelligenceContext:
    """Optional intelligence layer access for the agent runtime.

    Provides strategy tips and cross-session insights for prompt
    injection. All methods are safe to call when the intelligence
    subsystem is disabled (they return empty lists).
    """

    def __init__(
        self,
        *,
        insight_store: Any | None = None,
        feedback_store: Any | None = None,
        meta_cognition: Any | None = None,
        autonomous_learner: Any | None = None,
        tips_limit: int = 20,
        insights_limit: int = 12,
    ):
        self._insight_store = insight_store
        self._feedback_store = feedback_store
        self._meta = meta_cognition
        self._autonomous_learner = autonomous_learner
        self._tips_limit = tips_limit
        self._insights_limit = insights_limit

    def get_strategy_tips(self, query: str = "") -> list[str]:
        """Return active strategy tips relevant to the query."""
        if self._meta is None:
            return []
        try:
            return self._meta.get_active_tips(query)[: self._tips_limit]
        except Exception:
            logger.debug("Failed to fetch strategy tips", exc_info=True)
            return []

    def get_insights(self, query: str = "") -> list[str]:
        """Return top active insights for prompt context.

        If a query is provided, prefer semantically relevant insights.
        """
        if self._insight_store is None:
            return []
        try:
            if query and hasattr(self._insight_store, "search"):
                rows = self._insight_store.search(
                    query, status="active", limit=self._insights_limit
                )
                if not rows:
                    rows = self._insight_store.list(status="active", limit=self._insights_limit)
            else:
                rows = self._insight_store.list(status="active", limit=self._insights_limit)
            rendered: list[str] = []
            for ins in rows:
                insight_type = str(getattr(ins, "insight_type", "")).strip().lower()
                prefix = f"[{insight_type}] " if insight_type else ""
                rendered.append(f"{prefix}{ins.title}: {ins.content}")
            return rendered
        except Exception:
            logger.debug("Failed to fetch insights", exc_info=True)
            return []

    def observe_turn(
        self,
        *,
        session_id: str,
        user_text: str,
        assistant_text: str,
        source_event_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Forward chat turns to autonomous learner when enabled."""
        if self._autonomous_learner is None:
            return []
        try:
            rows = self._autonomous_learner.observe_turn(
                session_id=session_id,
                user_text=user_text,
                assistant_text=assistant_text,
                source_event_id=source_event_id,
            )
            return [row.to_dict() for row in rows]
        except Exception:
            logger.debug("Failed to observe turn for autonomous learning", exc_info=True)
            return []


class AgentRunner:
    """Structured event-log runtime for a single configured agent."""

    def __init__(
        self,
        *,
        agent_id: str,
        provider: LLMProvider,
        session_store: SessionStore,
        tools: ToolRegistry,
        prompt_composer: PromptComposer,
        runtime_memory: RuntimeMemory,
        config: AgentRuntimeConfig,
        evidence_mode: bool = False,
        intelligence: IntelligenceContext | None = None,
    ):
        self.agent_id = agent_id
        self.provider = provider
        self.session_store = session_store
        self.tools = tools
        self.prompt_composer = prompt_composer
        self.runtime_memory = runtime_memory
        self.config = config
        self.evidence_mode = evidence_mode
        self.intelligence = intelligence or IntelligenceContext()

    async def run_turn(self, *, text: str, context: AgentRuntimeContext) -> AgentTurnResult:
        await asyncio.to_thread(self._ensure_session, context.session_id)
        event_ids: list[int] = []

        event_ids.append(
            await asyncio.to_thread(
                self.session_store.append_event,
                context.session_id,
                "user_message",
                {
                    "text": text,
                    "channel": context.channel,
                    "peer_id": context.peer_id,
                    "thread_id": context.thread_id,
                },
            )
        )

        events = await asyncio.to_thread(
            self.session_store.list_events,
            context.session_id,
            after_event_id=0,
            limit=5000,
        )
        compaction = await self._compact_events(context.session_id, events)
        if compaction.summary_event_id is not None:
            event_ids.append(compaction.summary_event_id)

        memory_hits = await asyncio.to_thread(self.runtime_memory.search, text, 6)
        strategy_tips = await asyncio.to_thread(self.intelligence.get_strategy_tips, text)
        insights = await asyncio.to_thread(self.intelligence.get_insights, text)
        approval_mode = getattr(
            getattr(self.tools, "permission_policy", None), "approval_mode", None
        )
        approval_mode_value = ""
        if approval_mode is not None:
            approval_mode_value = str(getattr(approval_mode, "value", approval_mode)).strip()
        instruction_layers = getattr(self.prompt_composer, "layered_instructions", None)
        instruction_sources: list[str] = []
        if instruction_layers is not None:
            raw_sources = getattr(instruction_layers, "source_paths", ())
            instruction_sources = [str(item) for item in raw_sources]
        system_prompt = self.prompt_composer.compose(
            PromptContext(
                summary_text=compaction.summary_text,
                memory_hits=memory_hits,
                runtime_constraints={
                    "agent_id": self.agent_id,
                    "session_id": context.session_id,
                    "max_steps": self.config.max_steps,
                    "tool_count": len(self.tools.schemas()),
                    "evidence_mode": self.evidence_mode,
                    "approval_mode": approval_mode_value,
                    "instruction_layer_count": len(instruction_sources),
                },
                strategy_tips=strategy_tips,
                insights=insights,
            )
        )

        messages = [{"role": "system", "content": system_prompt}]
        messages.extend(self._events_to_messages(compaction.prompt_events))
        tool_schemas = self.tools.schemas()
        diagnostics_payload = {
            "provider": str(self.provider.name),
            "model": str(getattr(self.provider, "model", "")),
            "system_prompt_chars": len(system_prompt),
            "prompt_message_count": len(messages),
            "prompt_tokens_estimate": self._estimate_messages_tokens(messages),
            "memory_hits": len(memory_hits),
            "tool_schema_count": len(tool_schemas),
            "evidence_mode": bool(self.evidence_mode),
            "approval_mode": approval_mode_value,
            "instruction_layer_count": len(instruction_sources),
            "instruction_layer_sources": instruction_sources,
            "compaction_triggered": bool(compaction.compaction_triggered),
            "summary_event_created": compaction.summary_event_id is not None,
            "covered_until_event_id": int(compaction.covered_until_event_id),
            "active_events_count": int(compaction.active_events_count),
            "active_events_token_estimate": int(compaction.active_events_token_estimate),
            "prompt_event_count": len(compaction.prompt_events),
        }
        event_ids.append(
            await asyncio.to_thread(
                self.session_store.append_event,
                context.session_id,
                "runtime_diagnostics",
                diagnostics_payload,
            )
        )

        turn_usage = UsageBreakdown(session_id=context.session_id, source="agent_runtime")
        for _ in range(self.config.max_steps):
            result = await asyncio.to_thread(
                self.provider.generate,
                messages,
                tool_schemas,
                "auto",
                False,
                self.config.timeout_s,
            )
            usage = UsageBreakdown.from_provider_result(
                result,
                provider=str(self.provider.name),
                model=str(getattr(self.provider, "model", "")),
                session_id=context.session_id,
                source="agent_runtime",
            )
            turn_usage = turn_usage.combine(usage)
            event_ids.append(
                await asyncio.to_thread(
                    self.session_store.append_event,
                    context.session_id,
                    "usage",
                    usage.to_payload(),
                )
            )
            if result.tool_calls:
                normalized_calls = self._normalize_tool_calls(result.tool_calls)
                messages.append(
                    {
                        "role": "assistant_tool_calls",
                        "tool_calls": [
                            {"id": call_id, "name": tc.name, "arguments": tc.arguments}
                            for tc, call_id in normalized_calls
                        ],
                    }
                )
                approval_request_id: str | None = None
                for tc, call_id in normalized_calls:
                    event_ids.append(
                        await asyncio.to_thread(
                            self.session_store.append_event,
                            context.session_id,
                            "tool_call",
                            {
                                "tool_name": tc.name,
                                "tool_input": tc.arguments,
                                "tool_call_id": call_id,
                            },
                        )
                    )
                    tool_result = await self.tools.execute(
                        tc.name,
                        tc.arguments,
                        ToolContext(
                            session_id=context.session_id,
                            agent_id=self.agent_id,
                            person_id=context.peer_id,
                        ),
                    )
                    payload = {
                        "tool_call_id": call_id,
                        "output": tool_result.output,
                        "status": tool_result.status,
                    }
                    event_ids.append(
                        await asyncio.to_thread(
                            self.session_store.append_event,
                            context.session_id,
                            "tool_result",
                            payload,
                        )
                    )
                    if tool_result.status == "needs_approval":
                        approval_request_id = tool_result.request_id
                        event_ids.append(
                            await asyncio.to_thread(
                                self.session_store.append_event,
                                context.session_id,
                                "approval_request",
                                {
                                    "request_id": approval_request_id,
                                    "tool_name": tc.name,
                                    "reason": tool_result.reason,
                                },
                            )
                        )
                        approval_text = f"Approval required. /approve {approval_request_id} or /deny {approval_request_id}"  # noqa: E501
                        event_ids.append(
                            await asyncio.to_thread(
                                self.session_store.append_event,
                                context.session_id,
                                "assistant_text",
                                {"text": approval_text},
                            )
                        )
                        return AgentTurnResult(
                            assistant_text=approval_text,
                            events=event_ids,
                            approval_request_id=approval_request_id,
                            input_tokens=turn_usage.input_tokens,
                            output_tokens=turn_usage.output_tokens,
                            cache_read_tokens=turn_usage.cache_read_tokens,
                            cache_creation_tokens=turn_usage.cache_creation_tokens,
                            cost_usd=turn_usage.effective_cost_usd or 0.0,
                            usage_available=turn_usage.usage_available,
                        )

                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "content": self._serialize_tool_payload_for_model(payload),
                        }
                    )
                if approval_request_id is not None:
                    return AgentTurnResult(
                        assistant_text="Approval required.",
                        events=event_ids,
                        approval_request_id=approval_request_id,
                        input_tokens=turn_usage.input_tokens,
                        output_tokens=turn_usage.output_tokens,
                        cache_read_tokens=turn_usage.cache_read_tokens,
                        cache_creation_tokens=turn_usage.cache_creation_tokens,
                        cost_usd=turn_usage.effective_cost_usd or 0.0,
                        usage_available=turn_usage.usage_available,
                    )
                continue

            final_text = result.text.strip() or "No response generated."
            if self.evidence_mode and not self._has_evidence_markers(final_text):
                final_text = (
                    "I need evidence before answering in researcher mode. "
                    "Provide sources or run a web search so I can cite them."
                )
            event_ids.append(
                await asyncio.to_thread(
                    self.session_store.append_event,
                    context.session_id,
                    "assistant_text",
                    {
                        "text": final_text,
                        "degraded": bool(result.degraded),
                        "degradation_reason": result.degradation_reason,
                        "provider_failures": list(result.provider_failures or []),
                        "partial": bool(result.partial),
                    },
                )
            )
            assistant_event_id = event_ids[-1]
            _ = await asyncio.to_thread(
                self.intelligence.observe_turn,
                session_id=context.session_id,
                user_text=text,
                assistant_text=final_text,
                source_event_id=f"session_event:{assistant_event_id}",
            )
            return AgentTurnResult(
                assistant_text=final_text,
                events=event_ids,
                input_tokens=turn_usage.input_tokens,
                output_tokens=turn_usage.output_tokens,
                cache_read_tokens=turn_usage.cache_read_tokens,
                cache_creation_tokens=turn_usage.cache_creation_tokens,
                cost_usd=turn_usage.effective_cost_usd or 0.0,
                usage_available=turn_usage.usage_available,
                degraded=bool(result.degraded),
                degradation_reason=result.degradation_reason,
                provider_failures=list(result.provider_failures or []),
            )

        fallback = "I hit the max runtime steps for this turn."
        event_ids.append(
            await asyncio.to_thread(
                self.session_store.append_event,
                context.session_id,
                "assistant_text",
                {
                    "text": fallback,
                    "degraded": False,
                    "degradation_reason": None,
                    "provider_failures": [],
                    "partial": False,
                },
            )
        )
        return AgentTurnResult(
            assistant_text=fallback,
            events=event_ids,
            input_tokens=turn_usage.input_tokens,
            output_tokens=turn_usage.output_tokens,
            cache_read_tokens=turn_usage.cache_read_tokens,
            cache_creation_tokens=turn_usage.cache_creation_tokens,
            cost_usd=turn_usage.effective_cost_usd or 0.0,
            usage_available=turn_usage.usage_available,
        )

    def _ensure_session(self, session_id: str) -> None:
        if not self.session_store.exists(session_id):
            self.session_store.create(
                session_id=session_id,
                provider=self.provider.name,
                model=getattr(self.provider, "model", "unknown"),
                web_mode="off",
                title=f"Gateway {self.agent_id}",
            )

    async def _compact_events(
        self,
        session_id: str,
        events: list[SessionEvent],
    ) -> _CompactionState:
        latest_summary = ""
        covered_until = 0
        for event in events:
            if event.type != "system_summary":
                continue
            latest_summary = str(event.payload.get("summary_text") or latest_summary)
            covered_until = max(
                covered_until, int(event.payload.get("covered_until_event_id") or 0)
            )

        active = [
            event
            for event in events
            if event.event_id > covered_until and event.type != "system_summary"
        ]
        active_token_estimate = self._estimate_events_tokens(active)
        if active_token_estimate <= self.config.token_limit:
            prompt_events = active[-self.config.recent_message_limit :]
            return _CompactionState(
                summary_text=latest_summary,
                prompt_events=prompt_events,
                summary_event_id=None,
                covered_until_event_id=covered_until,
                active_events_count=len(active),
                active_events_token_estimate=active_token_estimate,
                compaction_triggered=False,
            )

        if len(active) <= self.config.preserve_recent_events:
            prompt_events = active[-self.config.recent_message_limit :]
            return _CompactionState(
                summary_text=latest_summary,
                prompt_events=prompt_events,
                summary_event_id=None,
                covered_until_event_id=covered_until,
                active_events_count=len(active),
                active_events_token_estimate=active_token_estimate,
                compaction_triggered=False,
            )

        older = active[: -self.config.preserve_recent_events]
        recent = active[-self.config.preserve_recent_events :]
        summary_text = self._summarize_events(older)
        if latest_summary:
            summary_text = self._merge_summaries(latest_summary, summary_text)
        summary_event_id = await asyncio.to_thread(
            self.session_store.append_event,
            session_id,
            "system_summary",
            {
                "summary_text": summary_text,
                "covered_until_event_id": older[-1].event_id,
            },
        )
        prompt_events = recent[-self.config.recent_message_limit :]
        return _CompactionState(
            summary_text=summary_text,
            prompt_events=prompt_events,
            summary_event_id=summary_event_id,
            covered_until_event_id=older[-1].event_id,
            active_events_count=len(active),
            active_events_token_estimate=active_token_estimate,
            compaction_triggered=True,
        )

    @staticmethod
    def _estimate_events_tokens(events: list[SessionEvent]) -> int:
        total = 0
        for event in events:
            payload = json.dumps(event.payload, ensure_ascii=True, sort_keys=True)
            total += max(1, len(payload) // 4)
        return total

    @staticmethod
    def _estimate_messages_tokens(messages: list[dict[str, Any]]) -> int:
        total = 0
        for message in messages:
            content = message.get("content")
            if isinstance(content, str):
                total += max(1, len(content) // 4)
                continue
            payload = json.dumps(content, ensure_ascii=True, sort_keys=True)
            total += max(1, len(payload) // 4)
        return total

    @staticmethod
    def _summarize_events(events: list[SessionEvent]) -> str:
        lines: list[str] = []
        for idx, event in enumerate(events, start=1):
            if event.type == "user_message":
                text = str(event.payload.get("text") or "").strip().replace("\n", " ")
                lines.append(f"{idx}. user: {text[:160]}")
            elif event.type == "assistant_text":
                text = str(event.payload.get("text") or "").strip().replace("\n", " ")
                lines.append(f"{idx}. assistant: {text[:160]}")
            elif event.type == "tool_call":
                tool_name = str(event.payload.get("tool_name") or "unknown")
                lines.append(f"{idx}. tool_call: {tool_name}")
            elif event.type == "tool_result":
                status = str(event.payload.get("status") or "unknown")
                lines.append(f"{idx}. tool_result: {status}")
            elif event.type.startswith("approval_"):
                lines.append(f"{idx}. {event.type}")
        if not lines:
            return "No older events to summarize."
        return "Summary of prior events:\n" + "\n".join(lines[-50:])

    @staticmethod
    def _merge_summaries(previous: str, current: str) -> str:
        prev = previous.strip()
        cur = current.strip()
        if not prev:
            return cur
        if not cur:
            return prev
        return f"{prev}\n\n{cur}"

    @staticmethod
    def _events_to_messages(events: list[SessionEvent]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for event in events:
            if event.type == "user_message":
                rows.append(
                    {
                        "role": "user",
                        "content": sanitize_prompt_literal(str(event.payload.get("text") or "")),
                    }
                )
            elif event.type == "assistant_text":
                rows.append(
                    {
                        "role": "assistant",
                        "content": sanitize_prompt_literal(str(event.payload.get("text") or "")),
                    }
                )
            elif event.type == "system_summary":
                rows.append(
                    {
                        "role": "system",
                        "content": sanitize_prompt_literal(
                            str(event.payload.get("summary_text") or "")
                        ),
                    }
                )
            elif event.type == "tool_result":
                tool_prompt_payload = AgentRunner._sanitize_tool_result_for_prompt(event.payload)
                rows.append(
                    {
                        "role": "user",
                        "content": untrusted_context_block(
                            title="[Untrusted tool result context]",
                            payload=tool_prompt_payload,
                        ),
                    }
                )
        return rows

    @staticmethod
    def _has_evidence_markers(text: str) -> bool:
        value = str(text or "").strip()
        if not value:
            return False
        if "http://" in value or "https://" in value:
            return True
        if re.search(r"\[[^\]]+\]\([^)]+\)", value):
            return True
        lowered = value.lower()
        return "sources:" in lowered or "evidence:" in lowered

    @staticmethod
    def _normalize_tool_calls(tool_calls: list[Any]) -> list[tuple[Any, str]]:
        normalized: list[tuple[Any, str]] = []
        used: set[str] = set()
        for idx, tc in enumerate(tool_calls, start=1):
            base_id = AgentRunner._normalize_tool_call_id(getattr(tc, "id", ""), idx=idx)
            call_id = base_id
            suffix = 2
            while call_id in used:
                call_id = f"{base_id}_{suffix}"
                suffix += 1
            used.add(call_id)
            normalized.append((tc, call_id))
        return normalized

    @staticmethod
    def _normalize_tool_call_id(value: Any, *, idx: int) -> str:
        raw = str(value or "").strip()
        cleaned = re.sub(r"[^A-Za-z0-9_.:-]", "_", raw)
        cleaned = re.sub(r"_+", "_", cleaned).strip("._:-_")
        if not cleaned:
            cleaned = f"call_{idx}"
        return cleaned[:80]

    @staticmethod
    def _sanitize_tool_result_for_prompt(payload: dict[str, Any]) -> dict[str, Any]:
        tool_call_id = str(payload.get("tool_call_id") or "").strip()
        status = str(payload.get("status") or "unknown").strip() or "unknown"
        output = str(payload.get("output") or "")
        preview = output.strip()
        truncated = False
        if len(preview) > TOOL_RESULT_PROMPT_MAX_CHARS:
            preview = preview[:TOOL_RESULT_PROMPT_MAX_CHARS]
            truncated = True
        return {
            "tool_call_id": tool_call_id,
            "status": status,
            "output_preview": preview,
            "output_truncated": truncated,
        }

    def _serialize_tool_payload_for_model(self, payload: dict[str, Any]) -> str:
        compact = self._truncate_payload_for_model(payload, depth=0)
        serialized = json.dumps(compact, ensure_ascii=True, default=str)
        if len(serialized) <= TOOL_MESSAGE_MAX_CHARS:
            return serialized

        preview_limit = max(256, TOOL_MESSAGE_MAX_CHARS - 512)
        fallback = {
            "warning": "tool_output_truncated",
            "tool_call_id": str(payload.get("tool_call_id") or ""),
            "omitted_chars": max(0, len(serialized) - preview_limit),
            "preview": serialized[:preview_limit],
        }
        return json.dumps(fallback, ensure_ascii=True, default=str)

    def _truncate_payload_for_model(self, value: Any, *, depth: int) -> Any:
        if depth >= TOOL_PAYLOAD_MAX_DEPTH:
            return "<truncated:max_depth>"

        if isinstance(value, str):
            if len(value) <= TOOL_PAYLOAD_MAX_STRING_CHARS:
                return value
            omitted = len(value) - TOOL_PAYLOAD_MAX_STRING_CHARS
            return f"{value[:TOOL_PAYLOAD_MAX_STRING_CHARS]}... [truncated {omitted} chars]"

        if isinstance(value, list):
            limit = TOOL_PAYLOAD_MAX_ITEMS if depth == 0 else max(20, TOOL_PAYLOAD_MAX_ITEMS // 2)
            items = [
                self._truncate_payload_for_model(item, depth=depth + 1) for item in value[:limit]
            ]
            if len(value) > limit:
                items.append({"_truncated_items": len(value) - limit})
            return items

        if isinstance(value, dict):
            limit = TOOL_PAYLOAD_MAX_KEYS if depth == 0 else max(20, TOOL_PAYLOAD_MAX_KEYS // 2)
            out: dict[str, Any] = {}
            for idx, (key, item) in enumerate(value.items()):
                if idx >= limit:
                    out["_truncated_keys"] = len(value) - limit
                    break
                out[str(key)] = self._truncate_payload_for_model(item, depth=depth + 1)
            return out

        return value
