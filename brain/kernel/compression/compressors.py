"""Per-content-type compressors. Each keeps signal, drops bulk, stays reversible.

Every compressor here follows the same contract:

- It reduces a large payload to a high-signal digest.
- When (and only when) it *drops* information, it stashes the original in a
  :class:`~brain.kernel.compression.reversible_store.ReversibleStore` and embeds
  a ``<<restore:HASH note>>`` marker so the original is one lookup away.
- Lossless wins (e.g. collapsing exact-duplicate JSON rows) need no marker.
- It never raises on malformed input it can't improve — it returns the content
  unchanged with ``strategy="passthrough"``. Compression is an optimisation; a
  failure to optimise must never corrupt the payload (SecondBrain "fail
  visibly" — surfaced via the strategy field and metrics, not an exception).

Returned :class:`StrategyResult` carries the compressed text plus enough metrics
for the router to decide whether the result was worth keeping.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field

from .adaptive import compute_optimal_k
from .reversible_store import ReversibleStore, get_reversible_store, make_restore_marker

# Lines carrying high signal in logs/search output — errors first.
_ERROR_WORDS = re.compile(r"\b(ERROR|FAIL|FAILED|FATAL|CRITICAL|panic|exception)\b", re.IGNORECASE)
# The terminal line of a traceback, e.g. ``ValueError: bad`` — `\bERROR\b` misses
# it (no word boundary inside "ValueError"), yet it is the highest-signal line.
_EXCEPTION_LINE = re.compile(r"^\s*[A-Za-z_][\w.]*(Error|Exception|Warning)\b")
_WARN_WORDS = re.compile(r"\b(WARN|WARNING|deprecat)\b", re.IGNORECASE)
_INFO_WORDS = re.compile(r"\b(INFO)\b", re.IGNORECASE)
_DEBUG_WORDS = re.compile(r"\b(DEBUG|TRACE)\b", re.IGNORECASE)
_SUMMARY_LINE = re.compile(
    r"^(={3,}|-{3,}|\d+ (passed|failed|skipped|error|warning)|(Tests?|Build|Summary|Total))",
    re.IGNORECASE,
)
_STACK_FRAME = re.compile(
    r"(^\s*Traceback \(most recent call last\)"
    r'|^\s*File ".+", line \d+'
    r"|^\s*at [\w.$]+\("
    r"|^\s*--> .+:\d+:\d+)"
)


@dataclass
class StrategyResult:
    """What a compressor returns."""

    compressed: str
    strategy: str
    original_units: int = 0  # records / lines / matches before compression
    kept_units: int = 0
    restore_hash: str | None = None
    metadata: dict[str, object] = field(default_factory=dict)

    @property
    def changed(self) -> bool:
        return self.strategy != "passthrough"


# ─── JSON array ───────────────────────────────────────────────────────────


def compress_json_array(
    content: str,
    *,
    store: ReversibleStore | None = None,
    bias: float = 1.0,
    min_items: int = 5,
) -> StrategyResult:
    """Reduce a JSON array of records to representative rows.

    Lossless first: exact-duplicate rows collapse. If that already fits the
    adaptive budget the result is returned with no restore marker. Otherwise a
    lossy anchored selection runs — first rows, last rows, and the most
    *anomalous* middle rows (those whose key-set or values deviate from the
    norm) — with the original stashed for retrieval.
    """
    store = get_reversible_store() if store is None else store
    try:
        items = json.loads(content)
    except (json.JSONDecodeError, ValueError):
        return StrategyResult(content, "passthrough")
    if not isinstance(items, list) or len(items) <= min_items:
        return StrategyResult(content, "passthrough", original_units=_safe_len(items))

    n = len(items)
    rendered = [_canonical(item) for item in items]

    # Lossless pass: collapse exact duplicates, preserve first occurrence order.
    seen: dict[str, int] = {}
    unique_idx: list[int] = []
    for i, r in enumerate(rendered):
        if r not in seen:
            seen[r] = i
            unique_idx.append(i)
    duplicates_collapsed = n - len(unique_idx)

    # Size on a space-separated rendering so the adaptive sizer's word-bigram
    # saturation actually sees near-identical rows as redundant (canonical JSON
    # has no spaces, which would make every row look like one unique token).
    target = compute_optimal_k(
        [_sizing_repr(items[i]) for i in unique_idx],
        bias=bias,
        min_k=min_items,
        max_k=max(min_items, n),
    )

    if len(unique_idx) <= target:
        # Dedup alone got us under budget — fully lossless, no marker needed.
        if duplicates_collapsed == 0:
            return StrategyResult(content, "passthrough", original_units=n, kept_units=n)
        kept = [items[i] for i in unique_idx]
        return StrategyResult(
            json.dumps(kept, ensure_ascii=False),
            "json_dedup",
            original_units=n,
            kept_units=len(kept),
            metadata={"duplicates_collapsed": duplicates_collapsed},
        )

    keep_indices = _anchored_select(unique_idx, items, target)
    kept = [items[i] for i in sorted(keep_indices)]
    omitted = n - len(kept)

    content_hash = store.stash(content, note=f"{n} JSON records")
    note = f"{omitted} of {n} records omitted"
    if duplicates_collapsed:
        note += f" ({duplicates_collapsed} duplicates collapsed)"
    sentinel = {"_restore": make_restore_marker(content_hash, note)}
    out = json.dumps([*kept, sentinel], ensure_ascii=False)
    return StrategyResult(
        out,
        "json_crush",
        original_units=n,
        kept_units=len(kept),
        restore_hash=content_hash,
        metadata={"omitted": omitted, "duplicates_collapsed": duplicates_collapsed},
    )


def _anchored_select(unique_idx: list[int], items: list[object], target: int) -> set[int]:
    """Pick ``target`` indices: anchored first/last rows + anomalous middle.

    Anchors guard the head and tail (where summaries and totals tend to live);
    the middle budget goes to the rows that deviate most from the modal record
    shape, which is where surprises hide.
    """
    if target >= len(unique_idx):
        return set(unique_idx)
    first_n = max(1, int(target * 0.3))
    last_n = max(1, int(target * 0.15))
    first_n = min(first_n, len(unique_idx))
    last_n = min(last_n, len(unique_idx) - first_n)

    chosen: set[int] = set(unique_idx[:first_n])
    if last_n > 0:
        chosen.update(unique_idx[-last_n:])

    middle = [i for i in unique_idx if i not in chosen]
    remaining = target - len(chosen)
    if remaining > 0 and middle:
        modal = _modal_keys(items)  # computed once per call, passed to the scorer
        scored = sorted(middle, key=lambda i: _anomaly_score(items[i], modal), reverse=True)
        chosen.update(scored[:remaining])
    return chosen


def _modal_keys(items: list[object]) -> frozenset[str]:
    counter: Counter[str] = Counter()
    for item in items:
        if isinstance(item, dict):
            counter.update(item.keys())
    if not counter:
        return frozenset()
    threshold = len(items) / 2
    return frozenset(k for k, c in counter.items() if c >= threshold)


def _anomaly_score(item: object, modal: frozenset[str]) -> float:
    """How much ``item`` deviates from the modal shape — higher is more surprising."""
    score = 0.0
    if isinstance(item, dict):
        keys = frozenset(item.keys())
        score += len(keys ^ modal)  # symmetric difference from the modal shape
        if _ERROR_WORDS.search(_canonical(item)):
            score += 5.0
    elif _ERROR_WORDS.search(str(item)):
        score += 5.0
    return score


# ─── Logs ─────────────────────────────────────────────────────────────────

_LEVEL_SCORE = {"error": 1.0, "warn": 0.5, "info": 0.1, "debug": 0.05, "unknown": 0.1}


def compress_logs(
    content: str,
    *,
    store: ReversibleStore | None = None,
    bias: float = 1.0,
    max_total_lines: int = 120,
    context_lines: int = 2,
) -> StrategyResult:
    """Keep the lines that matter in a log: errors, stack traces, summaries,
    deduped warnings, plus a little surrounding context. Everything else is
    dropped, original stashed for retrieval."""
    store = get_reversible_store() if store is None else store
    lines = content.split("\n")
    n = len(lines)
    if n <= 20:
        return StrategyResult(content, "passthrough", original_units=n, kept_units=n)

    levels: list[str] = []
    is_stack: list[bool] = []
    is_summary: list[bool] = []
    scores: list[float] = []
    for ln in lines:
        level = _classify_level(ln)
        stack = bool(_STACK_FRAME.search(ln))
        summary = bool(_SUMMARY_LINE.search(ln))
        score = _LEVEL_SCORE.get(level, 0.1) + (0.3 if stack else 0.0) + (0.4 if summary else 0.0)
        levels.append(level)
        is_stack.append(stack)
        is_summary.append(summary)
        scores.append(min(1.0, score))

    selected: set[int] = set()
    errors = [i for i, lv in enumerate(levels) if lv == "error"]
    warns = [i for i, lv in enumerate(levels) if lv == "warn"]
    selected.update(_first_last_top(errors, scores, cap=30))
    selected.update(_dedup_warnings(warns, lines)[:10])
    selected.update(i for i, s in enumerate(is_stack) if s)
    selected.update(i for i, s in enumerate(is_summary) if s)

    # Context around what we kept.
    for idx in list(selected):
        for j in range(max(0, idx - context_lines), min(n, idx + context_lines + 1)):
            selected.add(j)

    adaptive_max = compute_optimal_k(lines, bias=bias, min_k=10, max_k=max_total_lines)
    if len(selected) > adaptive_max:
        ranked = sorted(selected, key=lambda i: scores[i], reverse=True)[:adaptive_max]
        selected = set(ranked)

    if len(selected) >= n:
        return StrategyResult(content, "passthrough", original_units=n, kept_units=n)

    kept = sorted(selected)
    omitted = n - len(kept)
    content_hash = store.stash(content, note=f"{n}-line log")
    error_count = len(errors)
    warn_count = len(warns)
    marker = make_restore_marker(
        content_hash, f"{omitted} of {n} log lines omitted; {error_count} errors {warn_count} warns"
    )
    out = "\n".join(lines[i] for i in kept) + f"\n{marker}"
    return StrategyResult(
        out,
        "log_crush",
        original_units=n,
        kept_units=len(kept),
        restore_hash=content_hash,
        metadata={"omitted": omitted, "errors": error_count, "warns": warn_count},
    )


def _classify_level(line: str) -> str:
    if _ERROR_WORDS.search(line) or _EXCEPTION_LINE.match(line):
        return "error"
    if _WARN_WORDS.search(line):
        return "warn"
    if _INFO_WORDS.search(line):
        return "info"
    if _DEBUG_WORDS.search(line):
        return "debug"
    return "unknown"


def _first_last_top(indices: list[int], scores: list[float], *, cap: int) -> list[int]:
    if len(indices) <= cap:
        return indices
    keep = [indices[0], indices[-1]]
    rest = sorted(indices[1:-1], key=lambda i: scores[i], reverse=True)
    keep.extend(rest[: cap - 2])
    return keep


def _dedup_warnings(indices: list[int], lines: list[str]) -> list[int]:
    """Drop near-identical warnings — normalise the variable tail only so
    distinct categories that merely share a numeric suffix stay separate."""
    digit = re.compile(r"\d+")
    hexa = re.compile(r"0x[0-9a-fA-F]+")
    path = re.compile(r"/[\w/.-]+/")
    seen: set[str] = set()
    out: list[int] = []
    for i in indices:
        content = lines[i]
        split_at = next((k for k, c in enumerate(content) if c in ":="), len(content))
        norm = content[:split_at] + path.sub(
            "/P/", hexa.sub("H", digit.sub("N", content[split_at:]))
        )
        if norm not in seen:
            seen.add(norm)
            out.append(i)
    return out


# ─── Search results ───────────────────────────────────────────────────────

_SEARCH_LINE = re.compile(r"^(?P<file>[^\s:]+):(?P<line>\d+):(?P<body>.*)$")


def compress_search_results(
    content: str,
    *,
    store: ReversibleStore | None = None,
    bias: float = 1.0,
    query: str = "",
    max_per_file: int = 5,
    max_total: int = 40,
) -> StrategyResult:
    """Collapse grep/ripgrep output: keep the first and last hit per file plus
    the highest-scoring middle hits (query terms and error keywords boost),
    capped per-file and globally."""
    store = get_reversible_store() if store is None else store
    lines = content.split("\n")
    per_file: dict[str, list[tuple[int, str]]] = {}
    parsed_count = 0
    for ln in lines:
        m = _SEARCH_LINE.match(ln)
        if not m:
            continue
        parsed_count += 1
        per_file.setdefault(m.group("file"), []).append((int(m.group("line")), ln))

    total_matches = parsed_count
    if total_matches <= 10 or not per_file:
        return StrategyResult(content, "passthrough", original_units=total_matches)

    query_terms = {w for w in query.lower().split() if len(w) > 2}
    rendered = [ln for fl in per_file.values() for _, ln in fl]
    adaptive_total = compute_optimal_k(rendered, bias=bias, min_k=5, max_k=max_total)

    def file_priority(item: tuple[str, list[tuple[int, str]]]) -> tuple[int, int]:
        """Rank files by signal first, then match volume — so a single relevant
        hit (an error, or a query-term match) outranks a wall of boilerplate."""
        _, matches = item
        signal = 0
        for _, ln in matches:
            low = ln.lower()
            if _ERROR_WORDS.search(ln) or any(t in low for t in query_terms):
                signal = 1
                break
        return (signal, len(matches))

    kept_lines: list[str] = []
    kept = 0
    files_sorted = sorted(per_file.items(), key=file_priority, reverse=True)
    omitted_by_file: dict[str, int] = {}
    for file, matches in files_sorted:
        if kept >= adaptive_total:
            omitted_by_file[file] = len(matches)
            continue
        budget = min(max_per_file, adaptive_total - kept)
        chosen = _select_matches(matches, budget, query_terms)
        for _, ln in sorted(chosen, key=lambda t: t[0]):
            kept_lines.append(ln)
        kept += len(chosen)
        if len(chosen) < len(matches):
            omitted_by_file[file] = len(matches) - len(chosen)

    if kept >= total_matches:
        return StrategyResult(content, "passthrough", original_units=total_matches, kept_units=kept)

    omitted = total_matches - kept
    content_hash = store.stash(content, note=f"{total_matches} search matches")
    marker = make_restore_marker(
        content_hash, f"{omitted} of {total_matches} matches across {len(per_file)} files omitted"
    )
    out = "\n".join(kept_lines) + f"\n{marker}"
    return StrategyResult(
        out,
        "search_crush",
        original_units=total_matches,
        kept_units=kept,
        restore_hash=content_hash,
        metadata={"omitted": omitted, "files": len(per_file)},
    )


def _select_matches(
    matches: list[tuple[int, str]], budget: int, query_terms: set[str]
) -> list[tuple[int, str]]:
    if len(matches) <= budget:
        return matches
    chosen: list[tuple[int, str]] = [matches[0]]
    if matches[-1] is not matches[0] and budget > 1:
        chosen.append(matches[-1])

    def score(item: tuple[int, str]) -> float:
        body = item[1].lower()
        s = 0.5 if _ERROR_WORDS.search(item[1]) else 0.0
        s += sum(0.3 for term in query_terms if term in body)
        return s

    ranked = sorted(matches[1:-1], key=score, reverse=True)
    for item in ranked:
        if len(chosen) >= budget:
            break
        chosen.append(item)
    return chosen


# ─── Plain text (fallback) ────────────────────────────────────────────────


def compress_plain_text(
    content: str,
    *,
    store: ReversibleStore | None = None,
    max_chars: int = 4000,
    head_fraction: float = 0.6,
) -> StrategyResult:
    """Head/tail truncation for prose with no exploitable structure. The
    middle is dropped and a restore marker points at the full original — the
    safest possible reduction when nothing smarter applies."""
    store = get_reversible_store() if store is None else store
    if len(content) <= max_chars:
        return StrategyResult(content, "passthrough")
    head_len = int(max_chars * head_fraction)
    tail_len = max_chars - head_len
    head = content[:head_len].rsplit("\n", 1)[0] or content[:head_len]
    tail = content[-tail_len:].split("\n", 1)[-1] or content[-tail_len:]
    dropped = len(content) - len(head) - len(tail)
    content_hash = store.stash(content, note=f"{len(content)}-char text block")
    marker = make_restore_marker(content_hash, f"~{dropped} chars elided")
    out = f"{head}\n{marker}\n{tail}"
    return StrategyResult(
        out,
        "text_truncate",
        original_units=len(content),
        kept_units=len(head) + len(tail),
        restore_hash=content_hash,
        metadata={"dropped_chars": dropped},
    )


# ─── helpers ──────────────────────────────────────────────────────────────


def _canonical(item: object) -> str:
    return json.dumps(item, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


_DIGIT_RUN = re.compile(r"\d+")


def _sizing_repr(item: object) -> str:
    """Space-separated, digit-normalised rendering for the adaptive sizer.

    Numeric runs collapse to ``N`` so a monotonic ``id`` (or timestamp, or
    sequence number) doesn't make otherwise-identical records look unique to the
    bigram/simhash saturation check — which would defeat redundancy detection on
    exactly the tabular tool outputs this is meant to crush. Genuinely distinct
    rows (different text, statuses, shapes) still read as distinct, and the
    anomaly scorer — which runs on the *real* values — still rescues outliers.
    """
    spaced = json.dumps(item, sort_keys=True, ensure_ascii=False, default=str)
    return _DIGIT_RUN.sub("N", spaced)


def _safe_len(value: object) -> int:
    try:
        return len(value)  # type: ignore[arg-type]
    except TypeError:
        return 0


__all__ = [
    "StrategyResult",
    "compress_json_array",
    "compress_logs",
    "compress_search_results",
    "compress_plain_text",
]
