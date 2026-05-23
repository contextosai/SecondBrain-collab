"""Deterministic memory benchmark metrics."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence
from typing import Any

from brain.context.compaction import estimate_tokens
from brain.providers.cost import estimate_cost_usd

from .models import MemoryBenchmarkMetrics

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_ABSTENTION_ANSWERS = {
    "unknown",
    "not known",
    "not provided",
    "not available",
    "unanswerable",
    "no answer",
    "not enough information",
    "not captured",
}


def normalize_text(text: str) -> str:
    return " ".join(_TOKEN_RE.findall((text or "").lower()))


def text_tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall((text or "").lower())


def exact_match(actual: str, expected_answers: Sequence[str]) -> float:
    actual_norm = normalize_text(actual)
    if _is_expected_abstention(expected_answers):
        return 1.0 if actual_norm in _ABSTENTION_ANSWERS else 0.0
    if not actual_norm:
        return 0.0
    return 1.0 if any(actual_norm == normalize_text(answer) for answer in expected_answers) else 0.0


def token_f1(actual: str, expected_answers: Sequence[str]) -> float:
    actual_tokens = text_tokens(actual)
    if _is_expected_abstention(expected_answers):
        return 1.0 if normalize_text(actual) in _ABSTENTION_ANSWERS else 0.0
    if not actual_tokens:
        return 0.0
    best = 0.0
    actual_counts = Counter(actual_tokens)
    for answer in expected_answers:
        expected_tokens = text_tokens(answer)
        if not expected_tokens:
            continue
        overlap = sum((actual_counts & Counter(expected_tokens)).values())
        if overlap <= 0:
            continue
        precision = overlap / len(actual_tokens)
        recall = overlap / len(expected_tokens)
        best = max(best, 2 * precision * recall / (precision + recall))
    return round(best, 6)


def bleu1(actual: str, expected_answers: Sequence[str]) -> float:
    actual_tokens = text_tokens(actual)
    if _is_expected_abstention(expected_answers):
        return 1.0 if normalize_text(actual) in _ABSTENTION_ANSWERS else 0.0
    if not actual_tokens:
        return 0.0
    best = 0.0
    actual_counts = Counter(actual_tokens)
    for answer in expected_answers:
        expected_tokens = text_tokens(answer)
        if not expected_tokens:
            continue
        overlap = sum((actual_counts & Counter(expected_tokens)).values())
        precision = overlap / len(actual_tokens)
        brevity_penalty = 1.0
        if len(actual_tokens) < len(expected_tokens):
            brevity_penalty = math.exp(1 - (len(expected_tokens) / max(len(actual_tokens), 1)))
        best = max(best, precision * brevity_penalty)
    return round(best, 6)


def deterministic_judge(actual: str, expected_answers: Sequence[str]) -> float:
    if _is_expected_abstention(expected_answers):
        return 1.0 if normalize_text(actual) in _ABSTENTION_ANSWERS else 0.0
    if exact_match(actual, expected_answers) >= 1.0:
        return 1.0
    return 1.0 if token_f1(actual, expected_answers) >= 0.75 else 0.0


def beam_nugget_score(retrieved_text: str, gold_nuggets: Sequence[str]) -> float:
    if not gold_nuggets:
        return 0.0
    text = normalize_text(retrieved_text)
    hits = sum(1 for nugget in gold_nuggets if normalize_text(nugget) in text)
    if hits == len(gold_nuggets):
        return 1.0
    if hits > 0:
        return 0.5
    return 0.0


def retrieval_metrics(
    *,
    retrieved_ids: Sequence[str],
    retrieved_texts: Sequence[str],
    gold_support_ids: Sequence[str],
    gold_nuggets: Sequence[str],
    cutoff: int,
) -> dict[str, float]:
    cutoff = max(1, int(cutoff))
    ids = [str(item) for item in retrieved_ids[:cutoff] if str(item)]
    texts = [str(item) for item in retrieved_texts[:cutoff]]
    relevant_ids = {str(item) for item in gold_support_ids if str(item)}
    combined_text = "\n".join(texts)

    if relevant_ids:
        retrieved_set = set(ids)
        hit_ids = retrieved_set & relevant_ids
        precision = len(hit_ids) / max(len(ids), 1)
        recall = len(hit_ids) / max(len(relevant_ids), 1)
        jaccard = len(hit_ids) / max(len(retrieved_set | relevant_ids), 1)
        source_hit = 1.0 if hit_ids else 0.0
        relevances = [1 if item in relevant_ids else 0 for item in ids]
    else:
        normalized_nuggets = [
            value
            for value in dict.fromkeys(normalize_text(nugget) for nugget in gold_nuggets)
            if value
        ]
        combined_norm = normalize_text(combined_text)
        nugget_hits = {nugget for nugget in normalized_nuggets if nugget in combined_norm}
        denom = max(len(normalized_nuggets), 1)
        relevances = [
            1 if any(nugget in normalize_text(text) for nugget in normalized_nuggets) else 0
            for text in texts
        ]
        precision = sum(relevances) / max(len(ids), 1)
        recall = len(nugget_hits) / denom
        jaccard = recall
        source_hit = 1.0 if nugget_hits else 0.0

    f1_at_k = 0.0 if precision + recall == 0 else 2 * precision * recall / (precision + recall)
    mrr = 0.0
    for index, rel in enumerate(relevances, start=1):
        if rel:
            mrr = 1.0 / index
            break
    ndcg = _ndcg(relevances, cutoff)
    return {
        "precision_at_k": round(precision, 6),
        "recall_at_k": round(recall, 6),
        "f1_at_k": round(f1_at_k, 6),
        "mrr": round(mrr, 6),
        "ndcg_at_k": round(ndcg, 6),
        "source_hit_rate": round(source_hit, 6),
        "retrieval_jaccard": round(jaccard, 6),
    }


def build_efficiency_metrics(
    *,
    cutoff: int,
    full_history_text: str,
    memory_context_text: str,
    actual_answer: str,
    cost_model: str,
    memory_build_cost_usd: float = 0.0,
) -> dict[str, Any]:
    full_tokens = estimate_tokens(full_history_text)
    context_tokens = estimate_tokens(memory_context_text)
    output_tokens = estimate_tokens(actual_answer)
    full_cost = estimate_cost_usd(
        cost_model,
        input_tokens=full_tokens,
        output_tokens=output_tokens,
    )
    memory_cost = estimate_cost_usd(
        cost_model,
        input_tokens=context_tokens,
        output_tokens=output_tokens,
    )
    savings = full_tokens - context_tokens
    ratio = (context_tokens / full_tokens) if full_tokens else 0.0
    delta = full_cost - memory_cost
    if full_cost == 0.0 and memory_cost == 0.0 and memory_build_cost_usd == 0.0:
        break_even_turn = 0.0
        status = "free"
    elif delta <= 0:
        break_even_turn = None
        status = "not_reached"
    else:
        break_even_turn = memory_build_cost_usd / delta
        status = "reached"
    return {
        "cutoff": cutoff,
        "full_history_tokens": full_tokens,
        "memory_context_tokens": context_tokens,
        "token_savings": savings,
        "compression_ratio": round(ratio, 6),
        "input_tokens": context_tokens,
        "output_tokens": output_tokens,
        "cost_usd": round(memory_build_cost_usd + memory_cost, 8),
        "full_context_cost_usd": round(full_cost, 8),
        "memory_turn_cost_usd": round(memory_cost, 8),
        "memory_build_cost_usd": round(memory_build_cost_usd, 8),
        "break_even_turn": None if break_even_turn is None else round(break_even_turn, 6),
        "break_even_status": status,
    }


def answer_metrics(
    *,
    actual_answer: str,
    expected_answers: Sequence[str],
    retrieved_text: str,
    gold_nuggets: Sequence[str],
    judge_score: float | None = None,
) -> dict[str, float]:
    f1 = token_f1(actual_answer, expected_answers)
    return {
        "exact_match": exact_match(actual_answer, expected_answers),
        "f1": f1,
        "b1": bleu1(actual_answer, expected_answers),
        "j": deterministic_judge(actual_answer, expected_answers)
        if judge_score is None
        else round(max(0.0, min(float(judge_score), 1.0)), 6),
        "beam_score": beam_nugget_score(retrieved_text, gold_nuggets),
    }


def make_metrics(**values: Any) -> MemoryBenchmarkMetrics:
    return MemoryBenchmarkMetrics(**values)


def _is_expected_abstention(expected_answers: Sequence[str]) -> bool:
    normalized = [normalize_text(answer) for answer in expected_answers if normalize_text(answer)]
    return not normalized or all(answer in _ABSTENTION_ANSWERS for answer in normalized)


def _ndcg(relevances: Sequence[int], cutoff: int) -> float:
    if not relevances:
        return 0.0
    observed = list(relevances[:cutoff])
    dcg = sum(rel / math.log2(index + 2) for index, rel in enumerate(observed))
    ideal_count = min(sum(1 for rel in relevances if rel), cutoff)
    if ideal_count <= 0:
        return 0.0
    ideal = sum(1.0 / math.log2(index + 2) for index in range(ideal_count))
    return dcg / ideal if ideal else 0.0
