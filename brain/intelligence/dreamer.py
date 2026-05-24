"""Cross-session synthesis engine (the Dreamer)."""

from __future__ import annotations

import hashlib
import logging
import math
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from brain.eval import generate_with_prompt
from brain.intelligence.insight_store import InsightStore
from brain.intelligence.models import DreamReport, Insight
from brain.memory.store import MemoryStore, content_hash
from brain.prompts import PromptStore
from brain.state.event_log import EventLog

logger = logging.getLogger(__name__)
_PROMPT_STORE = PromptStore(allow_overrides=False)

_GAP_SIGNAL_PATTERN = re.compile(
    r"\b(block(?:ed|er)?|unknown|unclear|todo|to\s*do|follow[- ]?up|investigat(?:e|ion)|"
    r"pending|unresolved|not\s+sure|need\s+to\s+(?:verify|confirm|clarify))\b",
    re.IGNORECASE,
)

# Mirrors Anthropic's Dreams API: instructions are free-text steering capped
# at 4096 chars. Longer payloads are truncated rather than rejected so the
# call still succeeds — useful when a hook env var was set sloppily.
_INSTRUCTIONS_MAX_CHARS = 4096


def _normalize_instructions(instructions: str | None) -> str:
    if not instructions:
        return ""
    cleaned = str(instructions).strip()
    if not cleaned:
        return ""
    return cleaned[:_INSTRUCTIONS_MAX_CHARS]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _embed_text(text: str, *, dim: int = 256) -> list[float]:
    """Deterministic bag-of-words embedding for dedup similarity."""
    vec = [0.0] * dim
    tokens = [t for t in text.lower().split() if t]
    for token in tokens:
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        idx = int.from_bytes(digest[:2], "big") % dim
        sign = 1.0 if digest[2] % 2 == 0 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0.0:
        return [v / norm for v in vec]
    return vec


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):
        return 0.0
    return max(-1.0, min(1.0, sum(x * y for x, y in zip(a, b))))


class Dreamer:
    """Synthesize cross-session insights from episodic memory.

    The Dreamer composes over MemoryStore rather than extending
    MemoryConsolidator, keeping the well-tested consolidation code
    untouched.

    When an LLMProvider is available, it sends a synthesis prompt.
    Otherwise it falls back to deterministic heuristics that mirror
    MemoryConsolidator.synthesize_long_term() but produce Insight
    objects instead of LTM entries.
    """

    def __init__(
        self,
        memory_store: MemoryStore,
        insight_store: InsightStore,
        *,
        event_log: EventLog | None = None,
        llm_provider: Any | None = None,
        dedup_threshold: float = 0.85,
        auto_promote_threshold: float = 0.8,
    ):
        self.memory_store = memory_store
        self.insight_store = insight_store
        self.event_log = event_log
        self.llm_provider = llm_provider
        self.dedup_threshold = dedup_threshold
        self.auto_promote_threshold = auto_promote_threshold

    def dream(
        self,
        *,
        lookback_days: int = 30,
        dry_run: bool = False,
        instructions: str | None = None,
    ) -> DreamReport:
        """Run a dream cycle to discover cross-session insights.

        ``instructions`` mirrors Anthropic's Dreams API: free-text steering
        ("Focus on coding-style preferences; ignore one-off debugging
        notes"). The LLM path folds it into the synthesis prompt; the
        heuristic path records it on the report and event log so
        downstream tooling can audit what was requested even when no
        provider is available.
        """
        normalized = _normalize_instructions(instructions)
        # Pre-cache existing insight embeddings for O(n) dedup instead of O(n²).
        self._refresh_dedup_cache()
        if self.llm_provider is not None:
            return self._dream_with_llm(
                lookback_days=lookback_days,
                dry_run=dry_run,
                instructions=normalized,
            )
        return self._dream_heuristic(
            lookback_days=lookback_days,
            dry_run=dry_run,
            instructions=normalized,
        )

    def _refresh_dedup_cache(self) -> None:
        """Fetch all active insights and cache their embeddings."""
        existing = self.insight_store.list(status="active", limit=5000)
        self._dedup_cache: dict[str, list[float]] = {
            ins.insight_id: _embed_text(f"{ins.title} {ins.content}") for ins in existing
        }

    # ------------------------------------------------------------------
    # Heuristic fallback (no LLM required)
    # ------------------------------------------------------------------
    def _dream_heuristic(
        self,
        *,
        lookback_days: int = 30,
        dry_run: bool = False,
        instructions: str = "",
    ) -> DreamReport:
        since = (
            datetime.now(timezone.utc) - timedelta(days=max(1, int(lookback_days)))
        ).isoformat()
        episodes = self.memory_store.ep_list(since=since, limit=5000)
        diagnostics: dict[str, Any] = {
            "episodes_scanned": len(episodes),
            "episodes_with_events": 0,
            "events_scanned": 0,
            "unique_entities_seen": 0,
        }

        # Buckets for pattern detection
        entity_mentions: dict[str, dict[str, Any]] = {}
        theme_words: Counter[str] = Counter()
        gap_entity_mentions: dict[str, dict[str, Any]] = {}
        gap_generic: dict[str, Any] = {"count": 0, "episodes": set(), "summaries": []}
        episodes_with_events: set[str] = set()

        for episode in episodes:
            if episode.summary:
                words = re.findall(r"[a-zA-Z]{4,}", episode.summary.lower())
                theme_words.update(words)
                if self._is_gap_signal(episode.summary):
                    gap_generic["count"] += 1
                    gap_generic["episodes"].add(episode.episode_id)
                    gap_generic["summaries"].append(self._trim_snippet(episode.summary))

            events = self.memory_store.ee_list(episode.episode_id, limit=2000)
            if events:
                episodes_with_events.add(episode.episode_id)
            for event in events:
                diagnostics["events_scanned"] = int(diagnostics["events_scanned"]) + 1
                for entity in event.entities:
                    bucket = entity_mentions.setdefault(
                        entity,
                        {"count": 0, "episodes": set(), "summaries": []},
                    )
                    bucket["count"] += 1
                    bucket["episodes"].add(episode.episode_id)
                    if event.summary:
                        bucket["summaries"].append(event.summary[:200])
                if self._is_gap_signal(event.summary):
                    gap_generic["count"] += 1
                    gap_generic["episodes"].add(episode.episode_id)
                    if event.summary:
                        gap_generic["summaries"].append(self._trim_snippet(event.summary))
                    for entity in event.entities:
                        gap_bucket = gap_entity_mentions.setdefault(
                            entity,
                            {"count": 0, "episodes": set(), "summaries": []},
                        )
                        gap_bucket["count"] += 1
                        gap_bucket["episodes"].add(episode.episode_id)
                        if event.summary:
                            gap_bucket["summaries"].append(self._trim_snippet(event.summary))
        diagnostics["episodes_with_events"] = len(episodes_with_events)
        diagnostics["unique_entities_seen"] = len(entity_mentions)

        # Generate insight candidates
        candidates: list[Insight] = []

        # Pattern 1: Entities appearing across multiple sessions
        for entity, details in entity_mentions.items():
            episode_count = len(details["episodes"])
            if episode_count < 3:
                continue
            importance = min(0.9, 0.45 + episode_count * 0.08)
            context_snippets = details["summaries"][:3]
            content = f"Entity '{entity}' appears across {episode_count} sessions."
            if context_snippets:
                content += f" Context: {'; '.join(context_snippets)}"

            candidates.append(
                Insight(
                    insight_id=f"ins_{uuid4().hex}",
                    status="active",
                    insight_type="pattern",
                    title=f"Recurring entity: {entity}",
                    content=content,
                    content_hash=content_hash(content),
                    importance=importance,
                    source_episode_ids=sorted(details["episodes"]),
                    entities=[entity],
                    metadata={"method": "heuristic", "mention_count": details["count"]},
                )
            )

        # Pattern 2: Recurring theme words across summaries
        stop_words = {
            "that",
            "this",
            "with",
            "from",
            "have",
            "been",
            "were",
            "they",
            "their",
            "about",
            "would",
            "could",
            "should",
            "into",
            "also",
            "more",
            "some",
            "than",
            "then",
            "when",
            "which",
            "what",
            "will",
            "your",
            "does",
            "each",
            "made",
            "like",
            "just",
            "over",
            "such",
        }
        for word, count in theme_words.most_common(20):
            if word in stop_words or count < 5 or len(word) < 5:
                continue
            importance = min(0.75, 0.35 + count * 0.04)
            content = f"Theme '{word}' appears {count} times across session summaries."
            candidates.append(
                Insight(
                    insight_id=f"ins_{uuid4().hex}",
                    status="active",
                    insight_type="theme",
                    title=f"Recurring theme: {word}",
                    content=content,
                    content_hash=content_hash(content),
                    importance=importance,
                    metadata={"method": "heuristic", "word_count": count},
                )
            )

        # Pattern 3: Recurring unresolved/blocked signals ("knowledge gaps")
        for entity, details in gap_entity_mentions.items():
            episode_count = len(details["episodes"])
            if episode_count < 2:
                continue
            gap_count = int(details["count"])
            importance = min(0.88, 0.45 + episode_count * 0.12 + min(0.12, gap_count * 0.02))
            snippets = details["summaries"][:3]
            content = (
                f"Potential knowledge gap: '{entity}' appears in unresolved or blocked discussions "
                f"across {episode_count} sessions."
            )
            if snippets:
                content += f" Signals: {'; '.join(snippets)}"

            candidates.append(
                Insight(
                    insight_id=f"ins_{uuid4().hex}",
                    status="active",
                    insight_type="gap",
                    title=f"Open question around: {entity}",
                    content=content,
                    content_hash=content_hash(content),
                    importance=importance,
                    source_episode_ids=sorted(details["episodes"]),
                    entities=[entity],
                    metadata={"method": "heuristic", "gap_signal_count": gap_count},
                )
            )

        generic_gap_episodes = len(gap_generic["episodes"])
        if generic_gap_episodes >= 3:
            importance = min(0.78, 0.35 + generic_gap_episodes * 0.08)
            snippets = [s for s in gap_generic["summaries"][:3] if s]
            content = f"Unresolved or blocked topics recur across {generic_gap_episodes} sessions."
            if snippets:
                content += f" Signals: {'; '.join(snippets)}"
            candidates.append(
                Insight(
                    insight_id=f"ins_{uuid4().hex}",
                    status="active",
                    insight_type="gap",
                    title="Recurring unresolved work",
                    content=content,
                    content_hash=content_hash(content),
                    importance=importance,
                    source_episode_ids=sorted(gap_generic["episodes"]),
                    metadata={"method": "heuristic", "gap_signal_count": int(gap_generic["count"])},
                )
            )

        # Deduplicate against existing insights and persist
        created_ids: list[str] = []
        dedup_hits = 0
        promoted = 0

        for candidate in candidates:
            if self._is_duplicate(candidate):
                dedup_hits += 1
                continue
            if not dry_run:
                stored = self.insight_store.add(candidate, dedup=True)
                if stored.insight_id != candidate.insight_id:
                    dedup_hits += 1
                else:
                    created_ids.append(stored.insight_id)
                    if stored.importance >= self.auto_promote_threshold:
                        self.insight_store.promote_to_ltm(stored.insight_id, self.memory_store)
                        promoted += 1

        report = DreamReport(
            dry_run=dry_run,
            lookback_days=lookback_days,
            proposed=candidates,
            created_ids=created_ids,
            dedup_hits=dedup_hits,
            promoted_to_ltm=promoted,
            method="heuristic",
            diagnostics=self._build_heuristic_diagnostics(
                diagnostics=diagnostics,
                candidates_count=len(candidates),
                lookback_days=lookback_days,
            ),
            instructions=instructions,
        )

        self._log_dream_event(report, method="heuristic")

        return report

    # ------------------------------------------------------------------
    # LLM-assisted synthesis
    # ------------------------------------------------------------------
    def _dream_with_llm(
        self,
        *,
        lookback_days: int = 30,
        dry_run: bool = False,
        instructions: str = "",
    ) -> DreamReport:
        since = (
            datetime.now(timezone.utc) - timedelta(days=max(1, int(lookback_days)))
        ).isoformat()
        episodes = self.memory_store.ep_list(since=since, limit=200)

        # Retrieve a handful of high-importance LTMs for global context
        ltms = self.memory_store.ltm_list(sort="importance", limit=10)
        ltm_context = []
        for ltm in ltms:
            ltm_context.append(f"- [{ltm.category}] {ltm.content}")

        summaries: list[str] = []
        for ep in episodes:
            if ep.summary:
                label = ep.title or ep.episode_id
                summaries.append(f"[{label}] {ep.summary}")

        if not summaries:
            return DreamReport(
                dry_run=dry_run,
                lookback_days=lookback_days,
                method="llm",
                diagnostics={
                    "episodes_scanned": len(episodes),
                    "summaries_scanned": 0,
                    "reason": "No episode summaries available in lookback window for LLM synthesis.",  # noqa: E501
                },
                instructions=instructions,
            )

        ltm_context_text = "\n".join(ltm_context)
        summaries_text = "\n".join(summaries[:50])
        instructions_block = f"\nAdditional steering: {instructions}\n" if instructions else ""

        try:
            import json

            runtime = generate_with_prompt(
                self.llm_provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="intelligence.dreamer",
                variables={
                    "ltm_context": ltm_context_text,
                    "session_summaries": summaries_text,
                    "instructions_block": instructions_block,
                },
                tools=[],
                request_text="Synthesize cross-session insights.",
                context_text="\n\n".join(
                    chunk for chunk in (ltm_context_text, summaries_text) if chunk.strip()
                ),
                callsite="intelligence.dreamer",
                event_log=self.event_log,
            )
            raw = runtime.result.text.strip()
            # Extract JSON array from response
            start = raw.find("[")
            end = raw.rfind("]") + 1
            if start >= 0 and end > start:
                parsed = json.loads(raw[start:end])
            else:
                parsed = []
        except Exception:
            logger.warning("LLM dream synthesis failed, falling back to heuristic", exc_info=True)
            return self._dream_heuristic(lookback_days=lookback_days, dry_run=dry_run)

        candidates: list[Insight] = []
        for item in parsed:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title", "")).strip()
            body = str(item.get("content", "")).strip()
            if not title or not body:
                continue
            itype = str(item.get("insight_type", "theme"))
            if itype not in ("theme", "pattern", "gap", "connection"):
                itype = "theme"
            importance = max(0.0, min(1.0, float(item.get("importance", 0.5))))
            entities = [str(e) for e in item.get("entities", []) if e]

            content = f"{title}: {body}"
            candidates.append(
                Insight(
                    insight_id=f"ins_{uuid4().hex}",
                    status="active",
                    insight_type=itype,
                    title=title,
                    content=body,
                    content_hash=content_hash(content),
                    importance=importance,
                    entities=entities,
                    metadata={"method": "llm", "provider": self.llm_provider.name},
                )
            )

        created_ids: list[str] = []
        dedup_hits = 0
        promoted = 0

        for candidate in candidates:
            if self._is_duplicate(candidate):
                dedup_hits += 1
                continue
            if not dry_run:
                stored = self.insight_store.add(candidate, dedup=True)
                if stored.insight_id != candidate.insight_id:
                    dedup_hits += 1
                else:
                    created_ids.append(stored.insight_id)
                    # Establish graph link connecting this new insight to any related existing LTMs
                    for mem in ltms:
                        overlap = set(candidate.entities) & set(mem.entities)
                        if overlap and mem.status == "active":
                            try:
                                from brain.memory.models import MemoryLink

                                self.memory_store.link_add(
                                    MemoryLink(
                                        link_id="",
                                        from_id=stored.insight_id,
                                        to_id=mem.memory_id,
                                        link_type="builds_upon",
                                        metadata={
                                            "entities": list(overlap),
                                            "method": "dreamer_llm",
                                        },
                                    )
                                )
                            except Exception as e:
                                logger.debug(
                                    f"Failed to link insight {stored.insight_id} to LTM {mem.memory_id}: {e}"  # noqa: E501
                                )

                    if stored.importance >= self.auto_promote_threshold:
                        self.insight_store.promote_to_ltm(stored.insight_id, self.memory_store)
                        promoted += 1

        report = DreamReport(
            dry_run=dry_run,
            lookback_days=lookback_days,
            proposed=candidates,
            created_ids=created_ids,
            dedup_hits=dedup_hits,
            promoted_to_ltm=promoted,
            method="llm",
            diagnostics={
                "episodes_scanned": len(episodes),
                "summaries_scanned": len(summaries),
                "reason": ""
                if candidates
                else "LLM synthesis produced no valid insight candidates.",
            },
            instructions=instructions,
        )

        self._log_dream_event(report, method="llm")

        return report

    # ------------------------------------------------------------------
    # Event logging
    # ------------------------------------------------------------------
    def _log_dream_event(self, report: DreamReport, *, method: str) -> None:
        """Log a dream cycle to the event log if available and not dry-run."""
        if not self.event_log or report.dry_run:
            return
        self.event_log.log_event(
            event_type="dream_cycle",
            actor="dreamer",
            session_id="dreamer",
            inputs={
                "lookback_days": report.lookback_days,
                "dry_run": report.dry_run,
                "method": method,
                "instructions": report.instructions,
            },
            outputs={
                "proposed_count": len(report.proposed),
                "created_count": len(report.created_ids),
                "dedup_hits": report.dedup_hits,
                "promoted_to_ltm": report.promoted_to_ltm,
            },
            artifacts=report.created_ids,
            status="completed",
            trace_id=f"dream:{_utc_now()}",
            metadata={"source": "Dreamer", "method": method},
        )

    # ------------------------------------------------------------------
    # Dedup helpers
    # ------------------------------------------------------------------
    def _is_duplicate(self, candidate: Insight) -> bool:
        """Check if a candidate is semantically too similar to an existing insight."""
        candidate_vec = _embed_text(f"{candidate.title} {candidate.content}")
        cache = getattr(self, "_dedup_cache", {})
        for existing_vec in cache.values():
            if _cosine_similarity(candidate_vec, existing_vec) >= self.dedup_threshold:
                return True
        return False

    @staticmethod
    def _build_heuristic_diagnostics(
        *,
        diagnostics: dict[str, Any],
        candidates_count: int,
        lookback_days: int,
    ) -> dict[str, Any]:
        out = dict(diagnostics)
        if candidates_count > 0:
            out["reason"] = ""
            return out
        episodes_scanned = int(out.get("episodes_scanned", 0) or 0)
        episodes_with_events = int(out.get("episodes_with_events", 0) or 0)
        unique_entities = int(out.get("unique_entities_seen", 0) or 0)
        if episodes_scanned == 0:
            out["reason"] = f"No episodes found in the last {lookback_days} day(s)."
        elif episodes_with_events < 3:
            out["reason"] = (
                "Insufficient cross-session data: need events across at least 3 episodes "
                f"(found {episodes_with_events})."
            )
        elif unique_entities == 0:
            out["reason"] = "No entities detected in episodic events for this lookback window."
        else:
            out["reason"] = "No recurring patterns crossed current heuristic thresholds."
        return out

    @staticmethod
    def _is_gap_signal(text: str | None) -> bool:
        if not text:
            return False
        return _GAP_SIGNAL_PATTERN.search(text) is not None

    @staticmethod
    def _trim_snippet(text: str, limit: int = 180) -> str:
        return text.strip()[:limit]
