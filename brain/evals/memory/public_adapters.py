"""Public benchmark dataset adapters for memory evals."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .adapters import (
    GenericJsonMemoryAdapter,
    _ability,
    _first_answer,
    _first_str,
    _gold_nuggets,
    _str_list,
    _task_type,
)
from .models import MemoryBenchmarkCase, MemoryConversationTurn, MemorySuite


class LoCoMoAdapter(GenericJsonMemoryAdapter):
    suite: MemorySuite = "locomo"

    def _cases_from_payload(self, payload: Any) -> list[MemoryBenchmarkCase]:
        if isinstance(payload, list):
            cases: list[MemoryBenchmarkCase] = []
            for index, row in enumerate(payload):
                if isinstance(row, dict) and _looks_like_locomo_sample(row):
                    cases.extend(self._cases_from_sample(row, index))
                elif isinstance(row, dict):
                    cases.append(self._case_from_row(row, {}, index))
            return cases
        if isinstance(payload, dict) and _looks_like_locomo_sample(payload):
            return self._cases_from_sample(payload, 0)
        return super()._cases_from_payload(payload)

    def _case_from_row(
        self,
        row: dict[str, Any],
        conversations: dict[str, list[MemoryConversationTurn]],
        index: int,
    ) -> MemoryBenchmarkCase:
        case = super()._case_from_row(row, conversations, index)
        metadata = dict(case.metadata)
        metadata["multimodal_skipped"] = bool(row.get("image") or row.get("images"))
        return case.model_copy(update={"metadata": metadata})

    def _cases_from_sample(
        self, sample: dict[str, Any], sample_index: int
    ) -> list[MemoryBenchmarkCase]:
        sample_id = _first_str(sample, "sample_id", "id") or f"locomo_sample_{sample_index}"
        turns, multimodal_skipped = _locomo_turns(sample, sample_id)
        cases: list[MemoryBenchmarkCase] = []
        qa_rows = sample.get("qa") or sample.get("questions") or []
        if isinstance(qa_rows, dict):
            qa_rows = list(qa_rows.values())
        for index, row in enumerate(qa_rows if isinstance(qa_rows, list) else []):
            if not isinstance(row, dict):
                continue
            expected = _first_answer(row)
            cases.append(
                MemoryBenchmarkCase(
                    case_id=_first_str(row, "question_id", "id") or f"{sample_id}_qa_{index}",
                    suite=self.suite,
                    conversation_id=sample_id,
                    question=_first_str(row, "question", "query", "prompt"),
                    expected_answer=expected[0] if expected else "",
                    expected_answers=expected[1:],
                    ability_type=_locomo_ability(row),
                    task_type="qa",
                    conversation_turns=turns,
                    gold_support_ids=_locomo_support_ids(row, sample_id),
                    gold_nuggets=_gold_nuggets(row) or expected,
                    metadata={
                        "sample_id": sample_id,
                        "category": row.get("category"),
                        "question_type": row.get("question_type") or row.get("type"),
                        "multimodal_skipped": multimodal_skipped,
                    },
                )
            )
        cases.extend(_locomo_event_summary_cases(sample, sample_id, turns, multimodal_skipped))
        return cases


class LongMemEvalAdapter(GenericJsonMemoryAdapter):
    suite: MemorySuite = "longmemeval"

    def _cases_from_payload(self, payload: Any) -> list[MemoryBenchmarkCase]:
        if isinstance(payload, list):
            cases: list[MemoryBenchmarkCase] = []
            for index, row in enumerate(payload):
                if isinstance(row, dict) and _looks_like_longmemeval_row(row):
                    cases.append(self._case_from_official_row(row, index))
                elif isinstance(row, dict):
                    cases.append(self._case_from_row(row, {}, index))
            return cases
        if isinstance(payload, dict) and _looks_like_longmemeval_row(payload):
            return [self._case_from_official_row(payload, 0)]
        return super()._cases_from_payload(payload)

    def _case_from_official_row(self, row: dict[str, Any], index: int) -> MemoryBenchmarkCase:
        question_id = _first_str(row, "question_id", "case_id", "id") or f"longmemeval_{index}"
        turns, gold_support_ids = _longmemeval_turns(row, question_id)
        expected = _first_answer(row)
        answer_session_ids = _str_list(row, "answer_session_ids", "evidence_session_ids")
        haystack_session_ids = _str_list(row, "haystack_session_ids", "session_ids")
        question_type = _first_str(row, "question_type", "type", "category")
        ability = "abstention" if question_id.endswith("_abs") else _ability(row)
        return MemoryBenchmarkCase(
            case_id=question_id,
            suite=self.suite,
            conversation_id=_first_str(row, "conversation_id", "user_id") or question_id,
            question=_first_str(row, "question", "query", "prompt"),
            expected_answer=expected[0] if expected else "",
            expected_answers=expected[1:],
            ability_type=ability,
            task_type=_task_type(row, ability),
            conversation_turns=turns,
            gold_support_ids=gold_support_ids,
            gold_nuggets=_gold_nuggets(row) or expected,
            metadata={
                "question_type": question_type,
                "question_date": _first_str(row, "question_date", "date"),
                "answer_session_ids": answer_session_ids,
                "haystack_session_ids": haystack_session_ids,
                "abstention": question_id.endswith("_abs") or ability == "abstention",
            },
        )


class BeamAdapter(GenericJsonMemoryAdapter):
    suite: MemorySuite = "beam"

    def load(self, path: str, *, max_cases: int | None = None) -> list[MemoryBenchmarkCase]:
        root = Path(path)
        cases = _beam_cases_from_chat_tree(root)
        if not cases:
            cases = super().load(path, max_cases=max_cases)
        if max_cases is not None:
            return cases[: max(0, int(max_cases))]
        return cases

    def _case_from_row(
        self,
        row: dict[str, Any],
        conversations: dict[str, list[MemoryConversationTurn]],
        index: int,
    ) -> MemoryBenchmarkCase:
        case = super()._case_from_row(row, conversations, index)
        metadata = dict(case.metadata)
        metadata["scale_bucket"] = _first_str(row, "scale_bucket", "chat_size", "size", "tier")
        metadata["ability_type"] = _ability(row)
        return case.model_copy(update={"ability_type": _ability(row), "metadata": metadata})


def _looks_like_locomo_sample(row: dict[str, Any]) -> bool:
    return isinstance(row.get("conversation"), dict) and bool(row.get("qa") or row.get("questions"))


def _locomo_turns(
    sample: dict[str, Any], sample_id: str
) -> tuple[list[MemoryConversationTurn], bool]:
    conversation = (
        sample.get("conversation") if isinstance(sample.get("conversation"), dict) else {}
    )
    turns: list[MemoryConversationTurn] = []
    multimodal_skipped = False
    session_keys = sorted(
        [
            key
            for key, value in conversation.items()
            if key.startswith("session_") and isinstance(value, list)
        ],
        key=_session_sort_key,
    )
    for session_key in session_keys:
        session_id = f"{sample_id}_{session_key}"
        ts = _first_str(conversation, f"{session_key}_date_time") or None
        for index, item in enumerate(conversation.get(session_key) or []):
            if not isinstance(item, dict):
                continue
            content = _first_str(item, "text", "content", "message", "utterance")
            if not content:
                continue
            has_image = bool(item.get("img_url") or item.get("image") or item.get("images"))
            multimodal_skipped = multimodal_skipped or has_image
            turns.append(
                MemoryConversationTurn(
                    turn_id=_locomo_scoped_id(
                        _first_str(item, "dia_id", "turn_id", "id") or f"{session_key}_{index}",
                        sample_id,
                    ),
                    role=_first_str(item, "speaker", "role", "author") or "user",
                    content=content,
                    session_id=session_id,
                    ts=ts,
                    metadata={
                        k: v
                        for k, v in item.items()
                        if k not in {"text", "content", "message", "utterance"}
                    },
                )
            )
    return turns, multimodal_skipped


def _locomo_ability(row: dict[str, Any]) -> str:
    raw = _first_str(row, "question_type", "type", "category")
    category_map = {
        "1": "single_hop",
        "2": "temporal_reasoning",
        "3": "multi_hop",
        "4": "open_domain",
        "5": "adversarial",
    }
    if raw in category_map:
        return category_map[raw]
    return _ability(row)


def _locomo_support_ids(row: dict[str, Any], sample_id: str) -> list[str]:
    ids = _str_list(
        row,
        "gold_support_ids",
        "support_ids",
        "evidence",
        "evidence_ids",
        "source_ids",
    )
    return [_locomo_scoped_id(item, sample_id) for item in ids]


def _locomo_scoped_id(value: str, sample_id: str) -> str:
    raw = str(value).strip()
    if not raw:
        return raw
    return raw if raw.startswith(f"{sample_id}_") else f"{sample_id}_{raw}"


def _locomo_event_summary_cases(
    sample: dict[str, Any],
    sample_id: str,
    turns: list[MemoryConversationTurn],
    multimodal_skipped: bool,
) -> list[MemoryBenchmarkCase]:
    event_summary = sample.get("event_summary")
    if not isinstance(event_summary, dict):
        return []
    cases: list[MemoryBenchmarkCase] = []
    for index, (event_id, value) in enumerate(event_summary.items()):
        summary = _event_summary_text(value)
        if not summary:
            continue
        evidence = [_locomo_scoped_id(item, sample_id) for item in _event_summary_evidence(value)]
        cases.append(
            MemoryBenchmarkCase(
                case_id=f"{sample_id}_event_summary_{index}",
                suite="locomo",
                conversation_id=sample_id,
                question=f"Summarize the event evidence for {event_id}.",
                expected_answer=summary,
                ability_type="event_summary",
                task_type="event_summary",
                conversation_turns=turns,
                gold_support_ids=evidence,
                gold_nuggets=[summary],
                metadata={
                    "sample_id": sample_id,
                    "event_id": event_id,
                    "multimodal_skipped": multimodal_skipped,
                },
            )
        )
    return cases


def _event_summary_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        return _first_str(value, "summary", "event", "text", "description")
    if isinstance(value, list):
        parts = [_event_summary_text(item) for item in value]
        return " ".join(part for part in parts if part).strip()
    return ""


def _event_summary_evidence(value: Any) -> list[str]:
    if isinstance(value, dict):
        return _str_list(value, "evidence", "evidence_ids", "dia_ids", "support_ids", "source_ids")
    if isinstance(value, list):
        ids: list[str] = []
        for item in value:
            ids.extend(_event_summary_evidence(item))
        return [item for item in dict.fromkeys(ids) if item]
    return []


def _looks_like_longmemeval_row(row: dict[str, Any]) -> bool:
    return bool(row.get("haystack_sessions")) and bool(_first_str(row, "question", "query"))


def _longmemeval_turns(
    row: dict[str, Any], question_id: str
) -> tuple[list[MemoryConversationTurn], list[str]]:
    raw_sessions = row.get("haystack_sessions") or []
    if not isinstance(raw_sessions, list):
        return [], []
    session_ids = _str_list(row, "haystack_session_ids", "session_ids")
    session_dates = _str_list(row, "haystack_dates", "session_dates")
    answer_session_ids = set(_str_list(row, "answer_session_ids", "evidence_session_ids"))
    turns: list[MemoryConversationTurn] = []
    gold_support_ids: list[str] = []
    answer_session_turn_ids: list[str] = []
    for session_index, raw_session in enumerate(raw_sessions):
        session_id = (
            session_ids[session_index]
            if session_index < len(session_ids)
            else f"{question_id}_session_{session_index}"
        )
        ts = session_dates[session_index] if session_index < len(session_dates) else None
        session_turns = _session_turn_rows(raw_session)
        for turn_index, item in enumerate(session_turns):
            content = _first_str(item, "content", "text", "message", "utterance")
            if not content:
                continue
            turn_id = _first_str(item, "turn_id", "id", "message_id") or (
                f"{session_id}_turn_{turn_index}"
            )
            if bool(item.get("has_answer")):
                gold_support_ids.append(turn_id)
            if session_id in answer_session_ids:
                answer_session_turn_ids.append(turn_id)
            turns.append(
                MemoryConversationTurn(
                    turn_id=turn_id,
                    role=_first_str(item, "role", "speaker", "author") or "user",
                    content=content,
                    session_id=session_id,
                    ts=ts,
                    metadata={
                        k: v
                        for k, v in item.items()
                        if k not in {"content", "text", "message", "utterance"}
                    },
                )
            )
    if not gold_support_ids:
        gold_support_ids.extend(answer_session_turn_ids)
    return turns, [item for item in dict.fromkeys(gold_support_ids) if item]


def _session_turn_rows(raw_session: Any) -> list[dict[str, Any]]:
    if isinstance(raw_session, str):
        return [{"role": "conversation", "content": raw_session}]
    if isinstance(raw_session, dict):
        rows = (
            raw_session.get("turns")
            or raw_session.get("messages")
            or raw_session.get("dialogue")
            or raw_session.get("session")
            or []
        )
        if isinstance(rows, list):
            return [item for item in rows if isinstance(item, dict)]
        return []
    if isinstance(raw_session, list):
        out: list[dict[str, Any]] = []
        for item in raw_session:
            if isinstance(item, str):
                out.append({"role": "conversation", "content": item})
            elif isinstance(item, dict):
                out.append(item)
        return out
    return []


def _session_sort_key(value: str) -> tuple[int, str]:
    try:
        return int(value.rsplit("_", 1)[1]), value
    except (IndexError, ValueError):
        return 0, value


def _beam_cases_from_chat_tree(root: Path) -> list[MemoryBenchmarkCase]:
    if not root.is_dir():
        return []
    cases: list[MemoryBenchmarkCase] = []
    for probe_path in sorted(root.rglob("probing_questions.json")):
        conversation_dir = probe_path.parent.parent
        chat_path = conversation_dir / "chat.json"
        if not chat_path.exists():
            continue
        try:
            chat_payload = json.loads(chat_path.read_text(encoding="utf-8"))
            probe_payload = json.loads(probe_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        conversation_id = conversation_dir.name
        scale_bucket = conversation_dir.parent.name
        turns = _beam_turns_from_chat(chat_payload, conversation_id)
        if not turns or not isinstance(probe_payload, dict):
            continue
        for ability, rows in sorted(probe_payload.items()):
            if not isinstance(rows, list):
                continue
            for index, row in enumerate(rows):
                if not isinstance(row, dict):
                    continue
                expected = _beam_expected_answers(row)
                cases.append(
                    MemoryBenchmarkCase(
                        case_id=f"{conversation_id}_{ability}_{index}",
                        suite="beam",
                        conversation_id=conversation_id,
                        question=_first_str(row, "question", "query", "prompt"),
                        expected_answer=expected[0] if expected else "",
                        expected_answers=expected[1:],
                        ability_type=ability.strip().lower().replace("-", "_"),
                        task_type="event_summary" if ability == "summarization" else "qa",
                        conversation_turns=turns,
                        gold_support_ids=_beam_source_ids(row, conversation_id),
                        gold_nuggets=_gold_nuggets(row) or expected,
                        metadata={
                            "scale_bucket": scale_bucket,
                            "ability_type": ability,
                            "difficulty": row.get("difficulty"),
                            "source": "beam_github_chats",
                        },
                    )
                )
    return cases


def _beam_turns_from_chat(payload: Any, conversation_id: str) -> list[MemoryConversationTurn]:
    raw_messages: list[dict[str, Any]] = []
    _collect_beam_messages(payload, raw_messages)
    turns: list[MemoryConversationTurn] = []
    seen: set[str] = set()
    for index, item in enumerate(raw_messages):
        content = _first_str(item, "content", "text", "message", "utterance")
        if not content:
            continue
        raw_id = _first_str(item, "id", "turn_id", "message_id")
        turn_id = f"{conversation_id}_{raw_id}" if raw_id else f"{conversation_id}_turn_{index}"
        if turn_id in seen:
            continue
        seen.add(turn_id)
        turns.append(
            MemoryConversationTurn(
                turn_id=turn_id,
                role=_first_str(item, "role", "speaker", "author") or "user",
                content=content,
                session_id=conversation_id,
                metadata={
                    k: v
                    for k, v in item.items()
                    if k not in {"content", "text", "message", "utterance"}
                },
            )
        )
    return turns


def _collect_beam_messages(value: Any, out: list[dict[str, Any]]) -> None:
    if isinstance(value, dict):
        if _first_str(value, "content", "text", "message", "utterance"):
            out.append(value)
            return
        for key in ("turns", "messages", "chat"):
            child = value.get(key)
            if child is not None:
                _collect_beam_messages(child, out)
        for key, child in value.items():
            if str(key).startswith("plan-"):
                _collect_beam_messages(child, out)
        return
    if isinstance(value, list):
        for item in value:
            _collect_beam_messages(item, out)


def _beam_expected_answers(row: dict[str, Any]) -> list[str]:
    values = _first_answer(row)
    for key in (
        "ideal_response",
        "ideal_answer",
        "ideal_summary",
        "expected_compliance",
        "instruction_being_tested",
        "preference_being_tested",
    ):
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            values.append(value.strip())
    return [value for value in dict.fromkeys(values) if value]


def _beam_source_ids(row: dict[str, Any], conversation_id: str) -> list[str]:
    raw = row.get("source_chat_ids")
    ids: list[str] = []
    _collect_source_ids(raw, ids)
    if not ids:
        ids.extend(_str_list(row, "source_refs", "gold_support_ids", "support_ids"))
    return [f"{conversation_id}_{item}" if item.isdigit() else item for item in dict.fromkeys(ids)]


def _collect_source_ids(value: Any, out: list[str]) -> None:
    if isinstance(value, int | float):
        out.append(str(int(value)))
    elif isinstance(value, str) and value.strip():
        out.append(value.strip())
    elif isinstance(value, list | tuple | set):
        for item in value:
            _collect_source_ids(item, out)
    elif isinstance(value, dict):
        for item in value.values():
            _collect_source_ids(item, out)
