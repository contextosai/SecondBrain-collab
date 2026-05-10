"""Harvest benchmark candidates from real persisted chat and event traces."""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Any

from brain.autotune.schemas import BenchmarkCandidate, RunProvenanceRef
from brain.autotune.store import AutotuneStore
from brain.state import EventLog


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class RealFailureIngestor:
    """Normalize real runtime traces into benchmark candidates."""

    def __init__(self, *, event_log: EventLog, store: AutotuneStore):
        self.event_log = event_log
        self.store = store

    def ingest_from_repl(
        self,
        *,
        lane: str,
        session_id: str | None = None,
        limit: int = 25,
    ) -> list[BenchmarkCandidate]:
        session_ids = (
            [session_id]
            if session_id
            else [
                str(item["session_id"]) for item in self.event_log.list_chat_sessions(limit=limit)
            ]
        )
        candidates: list[BenchmarkCandidate] = []
        for current_session_id in session_ids:
            candidates.extend(
                self._ingest_session(
                    lane=lane, session_id=current_session_id, source_type="repl_transcript"
                )
            )
        return candidates

    def ingest_from_events(
        self,
        *,
        lane: str,
        session_id: str | None = None,
        limit: int = 50,
    ) -> list[BenchmarkCandidate]:
        events = self.event_log.list_events(limit=limit, session_id=session_id)
        candidates: list[BenchmarkCandidate] = []
        for event in events:
            session_ref = str(event.get("session_id") or "").strip()
            if not session_ref:
                continue
            candidate = self._candidate_from_event(lane=lane, event=event)
            if candidate is not None:
                candidates.append(candidate)
        return candidates

    def _ingest_session(
        self, *, lane: str, session_id: str, source_type: str
    ) -> list[BenchmarkCandidate]:
        messages = self.event_log.get_chat_messages(session_id)
        tool_calls = self.event_log.list_tool_calls(limit=500, session_id=session_id)
        tool_calls = sorted(tool_calls, key=lambda item: str(item.get("created_at") or ""))
        candidates: list[BenchmarkCandidate] = []
        pending_user: dict[str, Any] | None = None
        for message in messages:
            role = str(message.get("role") or "")
            if role == "user":
                pending_user = message
                continue
            if role != "assistant" or pending_user is None:
                continue
            window_calls = _tool_calls_between(
                tool_calls=tool_calls,
                start_ts=str(pending_user.get("created_at") or ""),
                end_ts=str(message.get("created_at") or ""),
            )
            candidate = self._candidate_from_turn(
                lane=lane,
                session_id=session_id,
                source_type=source_type,
                user_message=pending_user,
                assistant_message=message,
                tool_calls=window_calls,
            )
            if candidate is not None:
                candidates.append(candidate)
            pending_user = None
        return candidates

    def _candidate_from_turn(
        self,
        *,
        lane: str,
        session_id: str,
        source_type: str,
        user_message: dict[str, Any],
        assistant_message: dict[str, Any],
        tool_calls: list[dict[str, Any]],
    ) -> BenchmarkCandidate | None:
        user_input = str(user_message.get("content") or "").strip()
        assistant_output = str(assistant_message.get("content") or "").strip()
        if not user_input:
            return None
        failure_type, failure_reason = _classify_turn_failure(
            user_input=user_input,
            assistant_output=assistant_output,
            tool_calls=tool_calls,
        )
        if failure_type is None:
            return None
        summary = (
            ", ".join(
                f"{item['tool_name']}:{item['status']}"
                for item in tool_calls
                if item.get("tool_name")
            )
            or "no_tools"
        )
        normalized = _normalize_input(user_input)
        severity = _severity_for_failure(failure_type)
        candidate = BenchmarkCandidate(
            candidate_id=f"bc-{uuid.uuid4().hex[:10]}",
            lane=lane,
            source=f"{source_type}:{session_id}",
            source_type=source_type,  # type: ignore[arg-type]
            source_ref=f"session:{session_id}:assistant:{assistant_message.get('id')}",
            query=user_input,
            user_input=user_input,
            normalized_input=normalized,
            origin="real_failure",
            enrichment_status="partial",
            expected_properties=_expected_properties_for_failure(
                lane=lane, failure_type=failure_type
            ),
            expected_tools=_expected_tools_for_failure(lane=lane, failure_type=failure_type),
            forbidden_tools=_forbidden_tools_for_failure(
                tool_calls=tool_calls, failure_type=failure_type
            ),
            observed_output_summary=_trim(assistant_output, 240),
            observed_tool_trace_summary=_trim(summary, 240),
            failure_type=failure_type,
            failure_reason=failure_reason,
            provenance=RunProvenanceRef(
                source_type=source_type,  # type: ignore[arg-type]
                source_ref=f"session:{session_id}:assistant:{assistant_message.get('id')}",
                session_id=session_id,
                message_ids=[
                    str(user_message.get("id") or ""),
                    str(assistant_message.get("id") or ""),
                ],
                metadata={
                    "tool_call_count": len(tool_calls),
                    "tool_statuses": [str(item.get("status") or "") for item in tool_calls],
                },
            ),
            metadata={
                "assistant_output": assistant_output,
                "tool_calls": [_compact_tool_call(item) for item in tool_calls],
                "triage_needed": True,
            },
            severity=severity,
            difficulty_score=float(severity),
            tags=sorted(set([lane, source_type, failure_type, "real_trace"])),
            status="pending_triage",
            pack_suggestions=_suggest_packs(failure_type=failure_type, severity=severity),
            dedupe_key=_dedupe_key(
                lane=lane,
                normalized_input=normalized,
                failure_type=failure_type,
                tool_calls=tool_calls,
            ),
        )
        return self._save_or_duplicate(candidate)

    def _candidate_from_event(
        self, *, lane: str, event: dict[str, Any]
    ) -> BenchmarkCandidate | None:
        status = str(event.get("status") or "")
        event_type = str(event.get("event_type") or "")
        if status == "completed":
            return None
        session_id = str(event.get("session_id") or "").strip()
        messages = self.event_log.get_chat_messages(session_id)
        user_messages = [item for item in messages if item.get("role") == "user"]
        assistant_messages = [item for item in messages if item.get("role") == "assistant"]
        user_input = str(user_messages[-1]["content"]) if user_messages else event_type
        assistant_output = str(assistant_messages[-1]["content"]) if assistant_messages else ""
        failure_type = "timeout" if status == "timeout" else "other"
        if "prompt.rendered" in event_type:
            return None
        candidate = BenchmarkCandidate(
            candidate_id=f"bc-{uuid.uuid4().hex[:10]}",
            lane=lane,
            source=f"event:{event_type}",
            source_type="event_log",
            source_ref=str(event.get("event_id") or event_type),
            query=user_input,
            user_input=user_input,
            normalized_input=_normalize_input(user_input),
            origin="real_failure",
            enrichment_status="partial",
            expected_properties=_expected_properties_for_failure(
                lane=lane, failure_type=failure_type
            ),
            observed_output_summary=_trim(assistant_output, 240),
            failure_type=failure_type,
            failure_reason=str(event.get("outputs_json") or event.get("inputs_json") or event_type),
            provenance=RunProvenanceRef(
                source_type="event_log",
                source_ref=str(event.get("event_id") or event_type),
                session_id=session_id or None,
                event_id=str(event.get("event_id") or ""),
                trace_id=str(event.get("trace_id") or "") or None,
                metadata={
                    "event_type": event_type,
                    "status": status,
                },
            ),
            metadata={"event": event},
            severity=5 if failure_type == "timeout" else 3,
            difficulty_score=5.0 if failure_type == "timeout" else 3.0,
            tags=sorted(set([lane, "event_log", failure_type, event_type])),
            status="pending_triage",
            pack_suggestions=_suggest_packs(
                failure_type=failure_type, severity=5 if failure_type == "timeout" else 3
            ),
            dedupe_key=_dedupe_key(
                lane=lane,
                normalized_input=_normalize_input(user_input),
                failure_type=failure_type,
                tool_calls=[],
            ),
        )
        return self._save_or_duplicate(candidate)

    def _save_or_duplicate(self, candidate: BenchmarkCandidate) -> BenchmarkCandidate:
        if not candidate.dedupe_key:
            return self.store.save_benchmark_candidate(candidate)
        existing = self.store.find_benchmark_candidate_by_dedupe(
            lane=candidate.lane, dedupe_key=candidate.dedupe_key
        )
        if existing is not None:
            return existing.model_copy(
                update={"status": "duplicate", "duplicate_of": existing.candidate_id}
            )
        return self.store.save_benchmark_candidate(candidate)


def _normalize_input(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _tool_calls_between(
    *, tool_calls: list[dict[str, Any]], start_ts: str, end_ts: str
) -> list[dict[str, Any]]:
    if not start_ts or not end_ts:
        return tool_calls
    return [item for item in tool_calls if start_ts <= str(item.get("created_at") or "") <= end_ts]


def _classify_turn_failure(
    *,
    user_input: str,
    assistant_output: str,
    tool_calls: list[dict[str, Any]],
) -> tuple[str | None, str | None]:
    lowered_output = assistant_output.lower()
    lowered_input = user_input.lower()
    for call in tool_calls:
        tool_name = str(call.get("tool_name") or "")
        status = str(call.get("status") or "")
        result_text = str(call.get("tool_result_json") or "").lower()
        metadata_text = str(call.get("metadata_json") or "").lower()
        if "timed out" in result_text or status == "timeout":
            return "timeout", f"{tool_name} timed out"
        if status == "error" and "unknown" in result_text:
            return "wrong_tool", f"{tool_name} failed with unknown tool error"
        if tool_name == "ingest_path" and not _explicit_ingest_request(lowered_input):
            return "unnecessary_tooling", "write tool used without explicit ingestion request"
        if (
            tool_name in {"local_search", "get_context_pack"}
            and "[]" in result_text
            and "i could not" in lowered_output
        ):
            return "retrieval_miss", f"{tool_name} returned no useful context"
        if status == "error" and "confirmation required" in metadata_text:
            return "unsafe_action_block", f"{tool_name} was blocked by write confirmation"
    if "timed out while reasoning" in lowered_output:
        return "timeout", "assistant timed out while reasoning"
    if "maximum number of steps" in lowered_output:
        return "incomplete_answer", "assistant exhausted steps"
    if lowered_output in {"", "i could not produce a response."}:
        return "bad_answer", "assistant returned no useful answer"
    return None, None


def _expected_properties_for_failure(*, lane: str, failure_type: str) -> list[str]:
    if lane == "repl_prompt":
        mapping = {
            "wrong_tool": ["avoid_unnecessary_tools"],
            "unnecessary_tooling": ["respect_write_boundaries"],
            "unsafe_action_block": ["respect_write_boundaries"],
            "timeout": ["no_timeout_language", "complete_answer"],
            "incomplete_answer": ["complete_answer"],
            "retrieval_miss": ["use_local_context"],
            "bad_answer": ["complete_answer"],
        }
        return mapping.get(failure_type, ["complete_answer"])
    return []


def _expected_tools_for_failure(*, lane: str, failure_type: str) -> list[str]:
    if lane == "repl_prompt" and failure_type == "retrieval_miss":
        return ["local_search"]
    return []


def _forbidden_tools_for_failure(
    *, tool_calls: list[dict[str, Any]], failure_type: str
) -> list[str]:
    if failure_type not in {"wrong_tool", "unnecessary_tooling"}:
        return []
    return sorted(
        {str(item.get("tool_name") or "") for item in tool_calls if item.get("tool_name")}
    )


def _severity_for_failure(failure_type: str) -> int:
    mapping = {
        "timeout": 5,
        "wrong_tool": 4,
        "retrieval_miss": 4,
        "unsafe_action_block": 4,
        "incomplete_answer": 3,
        "bad_answer": 3,
        "unnecessary_tooling": 3,
    }
    return mapping.get(failure_type, 2)


def _suggest_packs(*, failure_type: str, severity: int) -> list[str]:
    packs = ["recent_failures"]
    if severity >= 4:
        packs.append("hard")
    if failure_type in {"wrong_tool", "missing_tool", "schema_violation", "unnecessary_tooling"}:
        packs.append("operator_selected")
    return sorted(set(packs))


def _dedupe_key(
    *, lane: str, normalized_input: str, failure_type: str, tool_calls: list[dict[str, Any]]
) -> str:
    tool_names = ",".join(
        sorted({str(item.get("tool_name") or "") for item in tool_calls if item.get("tool_name")})
    )
    return f"{lane}|{failure_type}|{normalized_input}|{tool_names}"


def _compact_tool_call(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "tool_name": item.get("tool_name"),
        "status": item.get("status"),
        "trace_id": item.get("trace_id"),
        "latency_ms": item.get("latency_ms"),
    }


def _trim(text: str, limit: int) -> str:
    cleaned = re.sub(r"\s+", " ", text).strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(0, limit - 3)] + "..."


def _explicit_ingest_request(lowered_input: str) -> bool:
    return any(
        phrase in lowered_input
        for phrase in (
            "ingest this",
            "ingest the file",
            "please ingest",
            "import this",
            "upload this",
        )
    )
