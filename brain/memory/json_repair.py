"""Lenient JSON parsing helpers for memory LLM outputs."""

from __future__ import annotations

import ast
import json
import re
from typing import Any


def parse_lenient_json_object(text: str) -> dict[str, Any] | None:
    value = parse_lenient_json(text, expected_type=dict)
    return value if isinstance(value, dict) else None


def parse_lenient_json_array(text: str) -> list[Any] | None:
    value = parse_lenient_json(text, expected_type=list)
    return value if isinstance(value, list) else None


def parse_lenient_json(
    text: str,
    *,
    expected_type: type[dict[str, Any]] | type[list[Any]],
) -> Any | None:
    if not text or expected_type not in {dict, list}:
        return None
    opener, closer = ("{", "}") if expected_type is dict else ("[", "]")
    for candidate in _candidate_payloads(text, opener=opener, closer=closer):
        parsed = _loads_candidate(candidate, opener=opener, closer=closer)
        if isinstance(parsed, expected_type):
            return parsed
    return None


def _candidate_payloads(text: str, *, opener: str, closer: str) -> list[str]:
    cleaned = _strip_code_fence(text.strip())
    candidates: list[str] = []
    if cleaned:
        candidates.append(cleaned)

    start = cleaned.find(opener)
    if start >= 0:
        balanced_end = _matching_end(cleaned, start=start, opener=opener, closer=closer)
        if balanced_end is not None:
            candidates.append(cleaned[start:balanced_end])
        last = cleaned.rfind(closer)
        if last > start:
            candidates.append(cleaned[start : last + 1])
        candidates.append(cleaned[start:])

    deduped: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        normalized = candidate.strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        deduped.append(normalized)
    return deduped


def _loads_candidate(candidate: str, *, opener: str, closer: str) -> Any | None:
    variants = [candidate, _repair_jsonish(candidate, opener=opener, closer=closer)]
    for variant in variants:
        try:
            return json.loads(variant)
        except Exception:
            pass

    for variant in variants:
        try:
            return ast.literal_eval(_json_literals_to_python(variant))
        except Exception:
            pass
    return None


def _repair_jsonish(candidate: str, *, opener: str, closer: str) -> str:
    repaired = candidate.strip().replace("\u201c", '"').replace("\u201d", '"')
    repaired = repaired.replace("\u2018", "'").replace("\u2019", "'")
    repaired = re.sub(r"\s*```\s*$", "", repaired).strip()
    repaired = re.sub(r",\s*([}\]])", r"\1", repaired)
    repaired = re.sub(r"([{,]\s*)([A-Za-z_][A-Za-z0-9_-]*)(\s*:)", r'\1"\2"\3', repaired)

    balance = _unquoted_count(repaired, opener) - _unquoted_count(repaired, closer)
    if balance > 0:
        repaired = f"{repaired}{closer * balance}"
    return repaired


def _json_literals_to_python(candidate: str) -> str:
    value = re.sub(r"\btrue\b", "True", candidate, flags=re.IGNORECASE)
    value = re.sub(r"\bfalse\b", "False", value, flags=re.IGNORECASE)
    value = re.sub(r"\bnull\b", "None", value, flags=re.IGNORECASE)
    return value


def _strip_code_fence(text: str) -> str:
    if not text.startswith("```"):
        return text
    stripped = re.sub(r"^```(?:json|javascript|js)?\s*", "", text, flags=re.IGNORECASE)
    return re.sub(r"\s*```$", "", stripped).strip()


def _matching_end(text: str, *, start: int, opener: str, closer: str) -> int | None:
    depth = 0
    in_string = False
    quote = ""
    escaped = False
    for idx in range(start, len(text)):
        char = text[idx]
        if in_string:
            if escaped:
                escaped = False
                continue
            if char == "\\":
                escaped = True
                continue
            if char == quote:
                in_string = False
            continue
        if char in {"'", '"'}:
            in_string = True
            quote = char
            continue
        if char == opener:
            depth += 1
        elif char == closer:
            depth -= 1
            if depth == 0:
                return idx + 1
    return None


def _unquoted_count(text: str, needle: str) -> int:
    count = 0
    in_string = False
    quote = ""
    escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
                continue
            if char == "\\":
                escaped = True
                continue
            if char == quote:
                in_string = False
            continue
        if char in {"'", '"'}:
            in_string = True
            quote = char
            continue
        if char == needle:
            count += 1
    return count
