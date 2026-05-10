"""Dataset adapters for memory benchmarks."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .models import MemoryBenchmarkCase, MemoryConversationTurn, MemoryDatasetAdapter, MemorySuite


def load_cases(
    suite: str,
    path: str | Path,
    *,
    max_cases: int | None = None,
) -> list[MemoryBenchmarkCase]:
    adapter = adapter_for_suite(suite)
    return adapter.load(str(path), max_cases=max_cases)


def adapter_for_suite(suite: str) -> MemoryDatasetAdapter:
    normalized = suite.strip().lower()
    if normalized == "synthetic":
        return SyntheticDatasetAdapter()
    if normalized == "locomo":
        from .public_adapters import LoCoMoAdapter

        return LoCoMoAdapter()
    if normalized == "longmemeval":
        from .public_adapters import LongMemEvalAdapter

        return LongMemEvalAdapter()
    if normalized == "beam":
        from .public_adapters import BeamAdapter

        return BeamAdapter()
    raise ValueError(f"Unsupported memory benchmark suite: {suite}")


class GenericJsonMemoryAdapter(MemoryDatasetAdapter):
    suite: MemorySuite = "synthetic"

    def load(self, path: str, *, max_cases: int | None = None) -> list[MemoryBenchmarkCase]:
        payloads = _read_payloads(Path(path))
        cases: list[MemoryBenchmarkCase] = []
        for payload in payloads:
            cases.extend(self._cases_from_payload(payload))
        if max_cases is not None:
            return cases[: max(0, int(max_cases))]
        return cases

    def _cases_from_payload(self, payload: Any) -> list[MemoryBenchmarkCase]:
        if isinstance(payload, list):
            return [self._case_from_row(row, {}, index) for index, row in enumerate(payload)]
        if not isinstance(payload, dict):
            return []

        conversations = _conversation_index(payload)
        rows = (
            payload.get("cases")
            or payload.get("questions")
            or payload.get("qa")
            or payload.get("examples")
            or payload.get("data")
            or []
        )
        if isinstance(rows, dict):
            rows = list(rows.values())
        if not isinstance(rows, list):
            rows = []
        if not rows and _turns_from_obj(payload):
            rows = [payload]
        return [
            self._case_from_row(row, conversations, index)
            for index, row in enumerate(rows)
            if isinstance(row, dict)
        ]

    def _case_from_row(
        self,
        row: dict[str, Any],
        conversations: dict[str, list[MemoryConversationTurn]],
        index: int,
    ) -> MemoryBenchmarkCase:
        conversation_id = _first_str(
            row,
            "conversation_id",
            "conversationId",
            "dialogue_id",
            "dialogueId",
            "chat_id",
            "chatId",
            "id_conversation",
        )
        turns = _turns_from_obj(row)
        if not turns and conversation_id:
            turns = conversations.get(conversation_id, [])
        if not turns and len(conversations) == 1:
            turns = next(iter(conversations.values()))
        question = _first_str(row, "question", "query", "prompt", "input")
        expected = _first_answer(row)
        ability = _ability(row)
        metadata = {k: v for k, v in row.items() if k not in {"messages", "turns", "dialogue"}}
        nested_metadata = metadata.pop("metadata", None)
        if isinstance(nested_metadata, dict):
            metadata.update({str(k): v for k, v in nested_metadata.items()})
        return MemoryBenchmarkCase(
            case_id=_first_str(row, "case_id", "caseId", "question_id", "questionId", "id")
            or f"{self.suite}_{index}",
            suite=self.suite,
            conversation_id=conversation_id or _first_str(row, "conversation", "dialogue") or "",
            question=question,
            expected_answer=expected[0] if expected else "",
            expected_answers=expected[1:],
            ability_type=ability,
            task_type=_task_type(row, ability),
            conversation_turns=turns,
            gold_support_ids=_str_list(
                row,
                "gold_support_ids",
                "support_ids",
                "source_ids",
                "source_refs",
                "source_references",
                "gold_source_refs",
                "source_ref_ids",
                "evidence_ids",
                "relevant_chunk_ids",
                "conversation_ids",
            ),
            gold_nuggets=_gold_nuggets(row),
            metadata=metadata,
        )


class SyntheticDatasetAdapter(GenericJsonMemoryAdapter):
    suite: MemorySuite = "synthetic"


def _read_payloads(path: Path) -> list[Any]:
    if path.is_dir():
        payloads: list[Any] = []
        for child in sorted([*path.glob("*.json"), *path.glob("*.jsonl")]):
            payloads.extend(_read_payloads(child))
        return payloads
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".jsonl":
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    return [json.loads(text)]


def _conversation_index(payload: dict[str, Any]) -> dict[str, list[MemoryConversationTurn]]:
    rows = payload.get("conversations") or payload.get("dialogues") or payload.get("chats") or []
    if isinstance(rows, dict):
        rows = list(rows.values())
    out: dict[str, list[MemoryConversationTurn]] = {}
    for index, row in enumerate(rows if isinstance(rows, list) else []):
        if not isinstance(row, dict):
            continue
        conversation_id = _first_str(row, "conversation_id", "id", "dialogue_id", "chat_id")
        out[conversation_id or f"conversation_{index}"] = _turns_from_obj(row)
    return out


def _turns_from_obj(obj: dict[str, Any]) -> list[MemoryConversationTurn]:
    raw = (
        obj.get("turns")
        or obj.get("messages")
        or obj.get("dialogue")
        or obj.get("conversation")
        or obj.get("history")
        or []
    )
    if isinstance(raw, str):
        return [
            MemoryConversationTurn(
                turn_id=_first_str(obj, "turn_id", "id") or "history_0",
                role="conversation",
                content=raw,
            )
        ]
    if isinstance(raw, dict):
        raw = raw.get("turns") or raw.get("messages") or list(raw.values())
    if not isinstance(raw, list):
        return []
    turns: list[MemoryConversationTurn] = []
    for index, item in enumerate(raw):
        if isinstance(item, str):
            turns.append(
                MemoryConversationTurn(turn_id=f"turn_{index}", role="conversation", content=item)
            )
            continue
        if not isinstance(item, dict):
            continue
        content = _first_str(item, "content", "text", "message", "utterance", "value")
        if not content:
            continue
        turn_id = _first_str(item, "turn_id", "id", "message_id") or f"turn_{index}"
        turns.append(
            MemoryConversationTurn(
                turn_id=turn_id,
                role=_first_str(item, "role", "speaker", "author") or "user",
                content=content,
                session_id=_first_str(item, "session_id", "sessionId") or "",
                ts=_first_str(item, "ts", "timestamp", "created_at") or None,
                metadata={k: v for k, v in item.items() if k not in {"content", "text", "message"}},
            )
        )
    return turns


def _first_str(row: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = row.get(key)
        if value is None:
            continue
        if isinstance(value, str):
            return value.strip()
        if isinstance(value, int | float):
            return str(value)
    return ""


def _first_answer(row: dict[str, Any]) -> list[str]:
    values: list[str] = []
    for key in (
        "expected_answers",
        "answers",
        "answer",
        "gold_answer",
        "reference",
        "expected_answer",
        "target",
        "ground_truth",
    ):
        value = row.get(key)
        if value is None:
            continue
        if isinstance(value, list):
            values.extend(str(item) for item in value if item is not None)
        else:
            values.append(str(value))
        if values:
            break
    return [value.strip() for value in values if value.strip()]


def _ability(row: dict[str, Any]) -> str:
    value = _first_str(
        row,
        "ability_type",
        "ability",
        "question_type",
        "questionType",
        "category",
        "type",
        "task",
    )
    return value.strip().lower().replace(" ", "_").replace("-", "_") or "information_extraction"


def _task_type(row: dict[str, Any], ability: str) -> str:
    raw = _first_str(row, "task_type", "task", "eval_type").lower()
    if raw:
        return raw.replace(" ", "_").replace("-", "_")
    if "summary" in ability or "summarization" in ability:
        return "event_summary"
    return "qa"


def _str_list(row: dict[str, Any], *keys: str) -> list[str]:
    for key in keys:
        value = row.get(key)
        if value is None:
            continue
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        if isinstance(value, str) and value.strip():
            return [part.strip() for part in value.split(",") if part.strip()]
    return []


def _gold_nuggets(row: dict[str, Any]) -> list[str]:
    values = _str_list(
        row,
        "gold_nuggets",
        "gold_nugget",
        "nuggets",
        "required_nuggets",
        "facts",
        "criteria",
        "rubric_criteria",
    )
    rubric = row.get("rubric")
    if isinstance(rubric, list):
        values.extend(str(item) for item in rubric if str(item).strip())
    elif isinstance(rubric, dict):
        values.extend(str(item) for item in rubric.values() if str(item).strip())
    return [value.strip() for value in dict.fromkeys(values) if value.strip()]
