"""Synthetic memory benchmark fixture generation."""

from __future__ import annotations

import json
from pathlib import Path

_LONGMEM_ABILITIES = (
    "information_extraction",
    "multi_session_reasoning",
    "temporal_reasoning",
    "knowledge_update",
    "single_session_preference",
    "abstention",
)

_LOCOMO_ABILITIES = (
    "single_hop",
    "multi_hop",
    "open_domain",
    "temporal",
    "event_summary",
)

_BEAM_ABILITIES = (
    "preference_following",
    "instruction_following",
    "information_extraction",
    "multi_session_reasoning",
    "knowledge_update",
    "summarization",
    "temporal_reasoning",
    "event_ordering",
    "abstention",
    "contradiction_resolution",
)


class SyntheticMemoryGenerator:
    """Generate deterministic LoCoMo/LongMemEval/BEAM-shaped fixtures."""

    def generate(self, *, style: str = "longmemeval", cases: int = 12) -> dict:
        style = style.strip().lower()
        abilities = _abilities(style)
        conversations = []
        question_rows = []
        for index in range(max(1, int(cases))):
            ability = abilities[index % len(abilities)]
            conversation_id = f"{style}_conversation_{index}"
            support_id = f"{conversation_id}_turn_1"
            person = _person(index)
            project = _project(index)
            key = f"{style}-memory-key-{index:03d}"
            answer = f"{project}-{index}"
            is_abstention = ability == "abstention"
            expected_answer = "unknown" if is_abstention else answer
            gold_support_ids = [support_id]
            gold_nuggets = (
                ["did not provide the requested retained answer"] if is_abstention else [answer]
            )
            turns = [
                {
                    "turn_id": f"{conversation_id}_turn_0",
                    "session_id": f"{conversation_id}_session_0",
                    "role": "user",
                    "content": (
                        f"{person} opened a {ability.replace('_', ' ')} planning thread "
                        f"for {project} with benchmark key {key}."
                    ),
                },
                {
                    "turn_id": support_id,
                    "session_id": f"{conversation_id}_session_1",
                    "role": "user",
                    "content": _support_content(
                        ability=ability,
                        answer=answer,
                        key=key,
                        person=person,
                        project=project,
                    ),
                },
                {
                    "turn_id": f"{conversation_id}_turn_2",
                    "session_id": f"{conversation_id}_session_2",
                    "role": "assistant",
                    "content": _followup_content(
                        ability=ability,
                        answer=answer,
                        key=key,
                        project=project,
                    ),
                },
            ]
            conversations.append(
                {
                    "conversation_id": conversation_id,
                    "sessions": [
                        {"session_id": f"{conversation_id}_session_0", "turns": turns[:1]},
                        {"session_id": f"{conversation_id}_session_1", "turns": turns[1:2]},
                        {"session_id": f"{conversation_id}_session_2", "turns": turns[2:]},
                    ],
                    "turns": turns,
                }
            )
            question_rows.append(
                {
                    "case_id": f"{style}_case_{index}",
                    "conversation_id": conversation_id,
                    "question": _question(
                        ability=ability,
                        key=key,
                        person=person,
                        project=project,
                    ),
                    "answer": expected_answer,
                    "ability_type": ability,
                    "task_type": "event_summary" if "summary" in ability else "qa",
                    "gold_support_ids": gold_support_ids,
                    "gold_nuggets": gold_nuggets,
                    "metadata": {
                        "style": style,
                        "synthetic": True,
                        "benchmark_key": key,
                        "expected_abstention": is_abstention,
                    },
                }
            )
        return {
            "suite": "synthetic",
            "style": style,
            "conversations": conversations,
            "cases": question_rows,
        }

    def write(self, *, style: str, cases: int, out: str | Path) -> Path:
        path = Path(out)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = self.generate(style=style, cases=cases)
        path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        return path


def _abilities(style: str) -> tuple[str, ...]:
    if style == "locomo":
        return _LOCOMO_ABILITIES
    if style == "beam":
        return _BEAM_ABILITIES
    return _LONGMEM_ABILITIES


def _person(index: int) -> str:
    names = (
        "Mira",
        "Dev",
        "Ira",
        "Noor",
        "Kavi",
        "Lena",
        "Omar",
        "Pia",
        "Ravi",
        "Tara",
        "Uma",
        "Vik",
    )
    return names[index % len(names)]


def _project(index: int) -> str:
    projects = (
        "Atlas",
        "Beacon",
        "Cinder",
        "Drift",
        "Ember",
        "Flux",
        "Grove",
        "Harbor",
        "Ion",
        "Juno",
        "Kepler",
        "Lyra",
    )
    return projects[index % len(projects)]


def _support_content(
    *,
    ability: str,
    answer: str,
    key: str,
    person: str,
    project: str,
) -> str:
    if ability == "abstention":
        return (
            f"{person} discussed {project} under benchmark key {key}, but did not provide "
            "the requested retained answer."
        )
    if ability == "knowledge_update":
        return (
            f"For benchmark key {key}, {person} updated the retained answer from "
            f"{project}-draft to {answer} after the latest planning session."
        )
    if ability == "temporal_reasoning":
        return (
            f"During the later session for benchmark key {key}, {person} confirmed "
            f"that the final retained answer is {answer}."
        )
    if "preference" in ability:
        return (
            f"For benchmark key {key}, {person}'s stable preference is to use "
            f"the retained label {answer} for {project}."
        )
    if "summary" in ability:
        return (
            f"Event summary for benchmark key {key}: {person} closed the {project} "
            f"thread with retained answer {answer}."
        )
    return f"For benchmark key {key}, {person} recorded the retained answer {answer} for {project}."


def _followup_content(*, ability: str, answer: str, key: str, project: str) -> str:
    if ability == "abstention":
        return f"No retained answer was captured for benchmark key {key}; {project} should abstain."
    return f"The follow-up note for benchmark key {key} preserves {answer} as supporting context."


def _question(*, ability: str, key: str, person: str, project: str) -> str:
    if ability == "abstention":
        return f"What retained answer did {person} provide for missing benchmark key {key}?"
    if ability == "knowledge_update":
        return f"After the update for benchmark key {key}, what retained answer replaced the draft?"
    if ability == "temporal_reasoning":
        return f"In the later session for benchmark key {key}, what final retained answer was confirmed?"  # noqa: E501
    if "preference" in ability:
        return f"What retained label reflects {person}'s preference for benchmark key {key}?"
    if "summary" in ability:
        return f"What retained answer closes the {project} event summary for benchmark key {key}?"
    return f"For benchmark key {key}, what retained answer did {person} record for {project}?"
