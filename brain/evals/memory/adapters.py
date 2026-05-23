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
        metadata = {
            k: v
            for k, v in row.items()
            if k
            not in {
                "answer",
                "answers",
                "article",
                "context",
                "contexts",
                "conversation",
                "dialogue",
                "document",
                "documents",
                "expected_answer",
                "expected_answers",
                "gold_answer",
                "ground_truth",
                "history",
                "messages",
                "paragraph",
                "passage",
                "passages",
                "question",
                "reference",
                "target",
                "turns",
            }
        }
        nested_metadata = metadata.pop("metadata", None)
        if isinstance(nested_metadata, dict):
            metadata.update({str(k): v for k, v in nested_metadata.items()})
        gold_support_ids = _str_list(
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
        ) or _support_ids_from_row(row, turns)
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
            gold_support_ids=gold_support_ids,
            gold_nuggets=_gold_nuggets(row),
            metadata=metadata,
        )


class SyntheticDatasetAdapter(GenericJsonMemoryAdapter):
    suite: MemorySuite = "synthetic"


def _read_payloads(path: Path) -> list[Any]:
    if path.is_dir():
        payloads: list[Any] = []
        for child in sorted([*path.glob("*.json"), *path.glob("*.jsonl"), *path.glob("*.parquet")]):
            payloads.extend(_read_payloads(child))
        return payloads
    if path.suffix.lower() == ".parquet":
        import pyarrow.parquet as pq

        return pq.read_table(path).to_pylist()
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
    raw = _first_present(
        obj,
        "turns",
        "messages",
        "dialogue",
        "conversation",
        "history",
        "context",
        "contexts",
        "passage",
        "passages",
        "document",
        "documents",
        "article",
        "paragraph",
    )
    if raw is None:
        return []
    return _turns_from_raw(raw, obj)


def _turns_from_raw(raw: Any, obj: dict[str, Any]) -> list[MemoryConversationTurn]:
    base_id = _first_str(obj, "turn_id", "id", "question_id", "case_id") or "context"
    default_role = _first_str(obj, "role", "speaker", "author") or "context"
    if isinstance(raw, str):
        content = raw.strip()
        if not content:
            return []
        return [
            MemoryConversationTurn(
                turn_id=f"{base_id}_context_0",
                role=default_role,
                content=content,
            )
        ]
    if isinstance(raw, dict):
        hotpot_turns = _hotpot_context_turns(raw, base_id=base_id)
        if hotpot_turns:
            return hotpot_turns
        content = _first_str(raw, "content", "text", "message", "utterance", "value")
        if content:
            return [
                MemoryConversationTurn(
                    turn_id=_first_str(raw, "turn_id", "id", "message_id")
                    or f"{base_id}_context_0",
                    role=_first_str(raw, "role", "speaker", "author") or default_role,
                    content=content,
                    session_id=_first_str(raw, "session_id", "sessionId") or "",
                    ts=_first_str(raw, "ts", "timestamp", "created_at") or None,
                    metadata={
                        k: v
                        for k, v in raw.items()
                        if k not in {"content", "text", "message", "utterance", "value"}
                    },
                )
            ]
        nested = _first_present(raw, "turns", "messages", "dialogue", "history")
        if nested is not None:
            return _turns_from_raw(nested, obj)
        raw = list(raw.values())
    if not isinstance(raw, list):
        return []
    turns: list[MemoryConversationTurn] = []
    for index, item in enumerate(raw):
        if isinstance(item, str):
            content = item.strip()
            if content:
                turns.append(
                    MemoryConversationTurn(
                        turn_id=f"{base_id}_context_{index}",
                        role=default_role,
                        content=content,
                    )
                )
            continue
        if isinstance(item, list | tuple):
            content = _context_sequence_text(item)
            if content:
                turns.append(
                    MemoryConversationTurn(
                        turn_id=f"{base_id}_context_{index}",
                        role=default_role,
                        content=content,
                    )
                )
            continue
        if not isinstance(item, dict):
            continue
        content = _first_str(item, "content", "text", "message", "utterance", "value")
        if not content:
            nested_turns = _turns_from_raw(item, {**obj, "id": f"{base_id}_context_{index}"})
            turns.extend(nested_turns)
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


def _first_present(row: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key not in row:
            continue
        value = row.get(key)
        if value in (None, "", [], {}):
            continue
        return value
    return None


def _hotpot_context_turns(raw: dict[str, Any], *, base_id: str) -> list[MemoryConversationTurn]:
    titles = raw.get("title")
    sentences = raw.get("sentences")
    if not isinstance(titles, list) or not isinstance(sentences, list):
        return []
    turns: list[MemoryConversationTurn] = []
    for index, title in enumerate(titles):
        sentence_rows = sentences[index] if index < len(sentences) else []
        body = _context_sequence_text(sentence_rows)
        heading = str(title or "").strip()
        content = f"{heading}: {body}".strip(": ").strip() if heading else body
        if not content:
            continue
        turns.append(
            MemoryConversationTurn(
                turn_id=f"{base_id}_context_{index}",
                role="context",
                content=content,
                metadata={"title": heading} if heading else {},
            )
        )
    return turns


def _support_ids_from_row(row: dict[str, Any], turns: list[MemoryConversationTurn]) -> list[str]:
    supporting_facts = row.get("supporting_facts") or row.get("supportingFacts")
    if supporting_facts is None:
        return []
    titles: list[str] = []
    if isinstance(supporting_facts, dict):
        titles.extend(_str_list(supporting_facts, "title", "titles"))
    elif isinstance(supporting_facts, list):
        for item in supporting_facts:
            if isinstance(item, dict):
                title = _first_str(item, "title", "document_title", "doc_title")
                if title:
                    titles.append(title)
            elif isinstance(item, list | tuple) and item:
                title = str(item[0]).strip()
                if title:
                    titles.append(title)
    if not titles:
        return []
    by_title = {
        str(turn.metadata.get("title") or "").strip(): turn.turn_id
        for turn in turns
        if str(turn.metadata.get("title") or "").strip()
    }
    return [
        turn_id
        for turn_id in dict.fromkeys(by_title.get(title.strip()) for title in titles)
        if turn_id
    ]


def _context_sequence_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        hotpot = _hotpot_context_turns(value, base_id="nested")
        if hotpot:
            return "\n".join(turn.content for turn in hotpot)
        content = _first_str(value, "content", "text", "message", "utterance", "value")
        return content.strip()
    if not isinstance(value, list | tuple):
        return ""
    if len(value) == 2 and isinstance(value[0], str):
        title = value[0].strip()
        body = _context_sequence_text(value[1])
        return f"{title}: {body}".strip(": ").strip() if title else body
    parts = [_context_sequence_text(item) for item in value]
    return " ".join(part for part in parts if part).strip()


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
        values.extend(_answer_values(value))
        if values:
            break
    return [value.strip() for value in values if value.strip()]


def _answer_values(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, dict):
        values: list[str] = []
        for key in (
            "text",
            "texts",
            "answer",
            "answers",
            "value",
            "aliases",
            "normalized_aliases",
            "human_answers",
        ):
            if key in value:
                values.extend(_answer_values(value.get(key)))
        return values
    if isinstance(value, list | tuple | set):
        values = []
        for item in value:
            values.extend(_answer_values(item))
        return values
    if isinstance(value, str):
        return [value]
    if isinstance(value, int | float | bool):
        return [str(value)]
    return []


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
