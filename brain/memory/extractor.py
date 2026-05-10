"""Rule-based turn memory extraction."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from brain.eval.prompt_runtime import generate_with_prompt
from brain.memory.evidence import chunk_source_evidence, extract_source_evidence_entities
from brain.memory.json_repair import parse_lenient_json_object
from brain.memory.models import EpisodicEvent, SourceEvidenceUnit, WorkingMemoryItem
from brain.memory.prompts import extraction_messages
from brain.memory.store import MemoryStore
from brain.prompts import PromptStore

_PROMPT_STORE = PromptStore(allow_overrides=False)


@dataclass(frozen=True)
class ExtractionResult:
    episode_id: str
    wm_upserts: list[WorkingMemoryItem] = field(default_factory=list)
    event_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "episode_id": self.episode_id,
            "wm_upserts": [item.to_dict() for item in self.wm_upserts],
            "event_ids": list(self.event_ids),
        }


class MemoryExtractor:
    """Low-latency rule extractor for WM + episodic events."""

    _PREFERENCE_PATTERNS: tuple[tuple[str, str], ...] = (
        (r"\bI\s+prefer\s+(.+?)(?:[.!?]|$)", "prefers"),
        (r"\balways\s+use\s+(.+?)(?:[.!?]|$)", "always_use"),
        (r"\bdon['’]?t\s+use\s+(.+?)(?:[.!?]|$)", "avoid"),
        (r"\bI\s+hate\s+(.+?)(?:[.!?]|$)", "dislikes"),
    )

    def __init__(
        self,
        store: MemoryStore,
        *,
        llm_provider: Any | None = None,
        llm_extraction: bool = False,
        llm_timeout_s: int = 20,
        event_log: Any | None = None,
    ):
        self.store = store
        self.llm_provider = llm_provider
        self.llm_extraction = bool(llm_extraction)
        self.llm_timeout_s = max(5, int(llm_timeout_s))
        self.event_log = event_log if event_log is not None else getattr(store, "event_log", None)

    def set_llm_provider(self, provider: Any | None) -> None:
        self.llm_provider = provider

    def extract_turn(
        self,
        *,
        session_id: str,
        user_message: str,
        assistant_message: str = "",
        tool_results: list[dict[str, Any]] | None = None,
        trace_id: str | None = None,
        turn_id: str | None = None,
    ) -> ExtractionResult:
        episode = self.store.get_or_create_session_episode(session_id, trace_id=trace_id)

        upserts: list[WorkingMemoryItem] = []
        event_ids: list[str] = []

        # User intent capture (lightweight scratch memory)
        intent_key = f"turn:{turn_id or 'latest'}"
        intent_item = self.store.wm_upsert(
            WorkingMemoryItem(
                session_id=session_id,
                memory_type="intent",
                key=intent_key,
                content=user_message.strip()[:400],
                confidence=0.6,
                metadata={"source": "rule_extractor", "kind": "user_intent"},
                turn_id=turn_id,
            )
        )
        upserts.append(intent_item)

        pref_items = self._extract_preferences(
            session_id=session_id, text=user_message, turn_id=turn_id
        )
        upserts.extend(pref_items)

        entity_items = self._extract_entities(
            session_id=session_id, text=user_message, turn_id=turn_id
        )
        upserts.extend(entity_items)
        llm_payload = self._extract_with_llm(
            session_id=session_id,
            user_message=user_message,
            assistant_message=assistant_message,
            tool_results=tool_results or [],
            trace_id=trace_id,
        )
        llm_upserts = self._apply_llm_working_memory(
            session_id=session_id,
            payload=llm_payload,
            turn_id=turn_id,
        )
        upserts.extend(llm_upserts)

        query_event = self.store.ee_append(
            EpisodicEvent(
                event_id="",
                episode_id=episode.episode_id,
                ts="",
                seq_no=0,
                event_type="user_query",
                actor="user",
                summary=user_message.strip()[:600],
                detail={
                    "turn_id": turn_id,
                    "wm_count": len(upserts),
                    "wm_rule_count": len(upserts) - len(llm_upserts),
                    "wm_llm_count": len(llm_upserts),
                    "llm_extraction_enabled": bool(
                        self.llm_extraction and self.llm_provider is not None
                    ),
                },
                entities=[item.key for item in entity_items if item.memory_type == "entity"],
                session_id=session_id,
                trace_id=trace_id,
                created_at="",
            )
        )
        event_ids.append(query_event.event_id)

        for tool_result in tool_results or []:
            tool_name = str(tool_result.get("tool_name") or "unknown")
            status = str(tool_result.get("status") or "ok")
            latency_ms = int(tool_result.get("latency_ms") or 0)
            tool_event = self.store.ee_append(
                EpisodicEvent(
                    event_id="",
                    episode_id=episode.episode_id,
                    ts="",
                    seq_no=0,
                    event_type="tool_use",
                    actor=f"tool:{tool_name}",
                    summary=f"{tool_name} {status}",
                    detail={
                        "tool_name": tool_name,
                        "status": status,
                        "latency_ms": latency_ms,
                    },
                    entities=[],
                    session_id=session_id,
                    trace_id=tool_result.get("trace_id") or trace_id,
                    created_at="",
                )
            )
            event_ids.append(tool_event.event_id)

        llm_event_ids = self._append_llm_events(
            episode_id=episode.episode_id,
            session_id=session_id,
            trace_id=trace_id,
            payload=llm_payload,
        )
        event_ids.extend(llm_event_ids)

        outcome_summary = (
            assistant_message.strip()[:600] if assistant_message.strip() else "Turn completed"
        )
        outcome_event = self.store.ee_append(
            EpisodicEvent(
                event_id="",
                episode_id=episode.episode_id,
                ts="",
                seq_no=0,
                event_type="outcome",
                actor="assistant",
                summary=outcome_summary,
                detail={
                    "turn_id": turn_id,
                    "tool_count": len(tool_results or []),
                    "working_memory": [item.to_dict() for item in upserts],
                    "llm_extraction_used": llm_payload is not None,
                },
                entities=[item.key for item in entity_items if item.memory_type == "entity"],
                session_id=session_id,
                trace_id=trace_id,
                created_at="",
            )
        )
        event_ids.append(outcome_event.event_id)

        self._upsert_turn_source_evidence(
            session_id=session_id,
            trace_id=trace_id,
            turn_id=turn_id,
            episode_id=episode.episode_id,
            user_message=user_message,
            assistant_message=assistant_message,
            query_event=query_event,
            outcome_event=outcome_event,
        )

        return ExtractionResult(
            episode_id=episode.episode_id,
            wm_upserts=upserts,
            event_ids=event_ids,
        )

    def _upsert_turn_source_evidence(
        self,
        *,
        session_id: str,
        trace_id: str | None,
        turn_id: str | None,
        episode_id: str,
        user_message: str,
        assistant_message: str,
        query_event: EpisodicEvent,
        outcome_event: EpisodicEvent,
    ) -> None:
        rows: list[tuple[str, EpisodicEvent, int, str]] = []
        for role, event, text in (
            ("user", query_event, user_message),
            ("assistant", outcome_event, assistant_message),
        ):
            for local_index, chunk in enumerate(
                chunk_source_evidence(text, max_chars=1200, overlap=160)
            ):
                rows.append((role, event, local_index, chunk))
        if not rows:
            return

        source_ref = f"chat:{session_id}:{turn_id or query_event.event_id}"
        chunk_count = len(rows)
        for chunk_index, (role, event, local_index, chunk) in enumerate(rows):
            anchor = f"{source_ref}:{role}:{local_index}"
            metadata = {
                "episode_id": episode_id,
                "turn_id": turn_id,
                "provenance": "source_evidence",
            }
            try:
                self.store.source_evidence_upsert(
                    SourceEvidenceUnit(
                        evidence_id="",
                        source_type="chat_turn",
                        source_ref=source_ref,
                        anchor=anchor,
                        content=chunk,
                        content_hash="",
                        chunk_index=chunk_index,
                        chunk_count=chunk_count,
                        session_id=session_id,
                        trace_id=trace_id,
                        event_id=event.event_id,
                        role=role,
                        entities=extract_source_evidence_entities(chunk),
                        metadata=metadata,
                        source_created_at=event.ts,
                    )
                )
            except Exception:
                continue

    def _extract_preferences(
        self, *, session_id: str, text: str, turn_id: str | None
    ) -> list[WorkingMemoryItem]:
        out: list[WorkingMemoryItem] = []
        for pattern, label in self._PREFERENCE_PATTERNS:
            for match in re.finditer(pattern, text, flags=re.IGNORECASE):
                value = match.group(1).strip().strip('"').strip("'")
                if not value:
                    continue
                key = self._normalize_key(value)
                item = self.store.wm_upsert(
                    WorkingMemoryItem(
                        session_id=session_id,
                        memory_type="preference_signal",
                        key=key,
                        content=f"{label}: {value}",
                        confidence=0.85,
                        metadata={
                            "source": "rule_extractor",
                            "pattern": pattern,
                            "source_type": "user_stated",
                        },
                        turn_id=turn_id,
                    )
                )
                out.append(item)
        return out

    def _extract_entities(
        self, *, session_id: str, text: str, turn_id: str | None
    ) -> list[WorkingMemoryItem]:
        values: set[str] = set()

        for match in re.findall(r"\b[A-Z][a-zA-Z0-9_]+(?:\s+[A-Z][a-zA-Z0-9_]+)*\b", text):
            cleaned = match.strip()
            if len(cleaned) < 3:
                continue
            values.add(cleaned)

        for match in re.findall(r"\/[a-zA-Z0-9_.\-/]+", text):
            values.add(match)

        out: list[WorkingMemoryItem] = []
        for entity in sorted(values)[:8]:
            key = self._normalize_key(entity)
            item = self.store.wm_upsert(
                WorkingMemoryItem(
                    session_id=session_id,
                    memory_type="entity",
                    key=key,
                    content=entity,
                    confidence=0.65,
                    metadata={"source": "rule_extractor"},
                    turn_id=turn_id,
                )
            )
            out.append(item)
        return out

    def _extract_with_llm(
        self,
        *,
        session_id: str,
        user_message: str,
        assistant_message: str,
        tool_results: list[dict[str, Any]],
        trace_id: str | None,
    ) -> dict[str, Any] | None:
        if not self.llm_extraction or self.llm_provider is None:
            return None

        turn_payload = {
            "user_message": user_message,
            "assistant_message": assistant_message,
            "tool_results": tool_results[:10],
        }
        turn_payload_json = json.dumps(turn_payload, ensure_ascii=True)

        # Pass a small window of recent active memories to the LLM as integer
        # handles. The integer mapping cuts context size and prevents the
        # model from inventing UUIDs when populating linked_memory_ids.
        index_to_memory_id = self._build_existing_memory_index(query=user_message)
        existing_memories_json = json.dumps(
            [
                {"id": idx, "content": index_to_memory_id[idx][1]}
                for idx in sorted(index_to_memory_id)
            ],
            ensure_ascii=True,
        )

        messages = list(extraction_messages(turn_payload_json))
        try:
            runtime = generate_with_prompt(
                self.llm_provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="memory.extractor.messages",
                variables={
                    "turn_payload_json": turn_payload_json,
                    "existing_memories_json": existing_memories_json,
                },
                override_messages=messages,
                tools=[],
                tool_choice="none",
                timeout_s=self.llm_timeout_s,
                request_text=user_message,
                context_text=turn_payload_json,
                callsite="memory.extractor",
                session_id=session_id,
                trace_id=trace_id,
                event_log=self.event_log,
            )
        except Exception:
            return None

        text = str(getattr(runtime.result, "text", "") or "").strip()
        if not text:
            return None

        parsed = self._parse_json_payload(text)
        if not isinstance(parsed, dict):
            return None

        # Resolve integer linked_memory_ids back to real UUIDs and stash
        # under a separate key so downstream link writers can use them.
        resolved_links = self._resolve_linked_memory_ids(parsed, index_to_memory_id)
        if resolved_links:
            parsed["_resolved_links"] = resolved_links
        return parsed

    def _build_existing_memory_index(
        self, *, query: str, limit: int = 24
    ) -> dict[int, tuple[str, str]]:
        """Return {integer_handle: (memory_id, content_preview)} for the LLM.

        We bias the window toward keyword-matching active memories so that
        the LLM has the best chance of recognising continuations of prior
        facts. Failure (no FTS, empty result) is silently treated as an
        empty index — the prompt still works without it.
        """
        try:
            results = self.store.ltm_search_fts(query, top_k=limit, status="active")
        except Exception:
            results = []
        seen: dict[str, str] = {}
        for row in results:
            if row.memory_id in seen:
                continue
            seen[row.memory_id] = row.content
            if len(seen) >= limit:
                break
        return {idx: (mid, content) for idx, (mid, content) in enumerate(seen.items())}

    @staticmethod
    def _linked_ids_for_row(
        payload: dict[str, Any] | None,
        section: str,
        key: str,
        content: str,
    ) -> list[str]:
        if not payload:
            return []
        resolved = payload.get("_resolved_links")
        if not isinstance(resolved, list):
            return []
        for entry in resolved:
            if not isinstance(entry, dict):
                continue
            if entry.get("section") != section:
                continue
            entry_key = str(entry.get("key") or "")
            entry_content = str(entry.get("content") or "")
            if entry_key and entry_key == key:
                return list(entry.get("linked_memory_ids") or [])
            if entry_content and entry_content == content:
                return list(entry.get("linked_memory_ids") or [])
        return []

    @staticmethod
    def _resolve_linked_memory_ids(
        payload: dict[str, Any],
        index_to_memory_id: dict[int, tuple[str, str]],
    ) -> list[dict[str, Any]]:
        if not index_to_memory_id:
            return []
        resolved: list[dict[str, Any]] = []
        for section in ("facts", "preferences", "habits"):
            rows = payload.get(section)
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                raw_links = row.get("linked_memory_ids")
                if not isinstance(raw_links, list):
                    continue
                target_ids: list[str] = []
                for raw in raw_links:
                    try:
                        idx = int(raw)
                    except (TypeError, ValueError):
                        continue
                    pair = index_to_memory_id.get(idx)
                    if pair is None:
                        continue
                    target_ids.append(pair[0])
                if not target_ids:
                    continue
                resolved.append(
                    {
                        "section": section,
                        "key": str(row.get("key") or ""),
                        "content": str(row.get("content") or ""),
                        "linked_memory_ids": target_ids,
                    }
                )
        return resolved

    def _apply_llm_working_memory(
        self,
        *,
        session_id: str,
        payload: dict[str, Any] | None,
        turn_id: str | None,
    ) -> list[WorkingMemoryItem]:
        if payload is None:
            return []
        out: list[WorkingMemoryItem] = []

        section_to_type = {
            "facts": "fact",
            "preferences": "preference_signal",
            "habits": "habit",
        }
        for section, memory_type in section_to_type.items():
            rows = payload.get(section)
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                content = str(row.get("content", "")).strip()
                if not content:
                    continue
                key = str(row.get("key", "")).strip() or self._normalize_key(content)
                confidence = float(row.get("confidence") or 0.5)
                entities = row.get("entities")
                metadata: dict[str, Any] = {
                    "source": "llm_extractor",
                    "section": section,
                    "entities": entities if isinstance(entities, list) else [],
                }
                resolved_links = self._linked_ids_for_row(payload, section, key, content)
                if resolved_links:
                    metadata["linked_memory_ids"] = resolved_links
                item = self.store.wm_upsert(
                    WorkingMemoryItem(
                        session_id=session_id,
                        memory_type=memory_type,
                        key=key,
                        content=content[:400],
                        confidence=max(0.0, min(1.0, confidence)),
                        metadata=metadata,
                        turn_id=turn_id,
                    )
                )
                out.append(item)

        entities = payload.get("entities")
        if isinstance(entities, list):
            for row in entities:
                if not isinstance(row, dict):
                    continue
                name = str(row.get("name", "")).strip()
                if not name:
                    continue
                confidence = float(row.get("confidence") or 0.5)
                entity_type = str(row.get("type", "")).strip()
                item = self.store.wm_upsert(
                    WorkingMemoryItem(
                        session_id=session_id,
                        memory_type="entity",
                        key=self._normalize_key(name),
                        content=name[:300],
                        confidence=max(0.0, min(1.0, confidence)),
                        metadata={
                            "source": "llm_extractor",
                            "entity_type": entity_type,
                        },
                        turn_id=turn_id,
                    )
                )
                out.append(item)
        return out

    def _append_llm_events(
        self,
        *,
        episode_id: str,
        session_id: str,
        trace_id: str | None,
        payload: dict[str, Any] | None,
    ) -> list[str]:
        if payload is None:
            return []
        event_ids: list[str] = []
        for section, event_type in (("decisions", "decision"), ("outcomes", "outcome")):
            rows = payload.get(section)
            if not isinstance(rows, list):
                continue
            for row in rows[:6]:
                if not isinstance(row, dict):
                    continue
                summary = str(row.get("summary", "")).strip()
                if not summary:
                    continue
                detail = row.get("detail")
                event = self.store.ee_append(
                    EpisodicEvent(
                        event_id="",
                        episode_id=episode_id,
                        ts="",
                        seq_no=0,
                        event_type=event_type,
                        actor="assistant",
                        summary=summary[:600],
                        detail=detail if isinstance(detail, dict) else {},
                        entities=[],
                        session_id=session_id,
                        trace_id=trace_id,
                        created_at="",
                    )
                )
                event_ids.append(event.event_id)
        return event_ids

    def _parse_json_payload(self, text: str) -> dict[str, Any] | None:
        return parse_lenient_json_object(text)

    @staticmethod
    def _normalize_key(value: str) -> str:
        key = re.sub(r"[^a-zA-Z0-9]+", "_", value.strip().lower()).strip("_")
        return key[:120] or "value"
