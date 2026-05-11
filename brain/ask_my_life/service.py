"""Ask My Life service — Antahkarana-powered briefing with Apple Mail/Calendar.

Flow
----
1. **Antahkarana pre-processing** — The moment prompt flows through the full
   cognitive loop (Prana → Indriya → Dhyana → Manas → Buddhi → Viveka) to
   score salience, recall past memories, align with goals, and gate ethics.
2. **Vault retrieval** (``ContextPackService``) — hybrid semantic + keyword
   search over local notes, docs, and decision log.
3. **Apple enrichment** (optional) — if ``AppleIntegrationService`` is provided,
   pull live email, calendar events, and reminders from local Apple apps.
4. **LLM synthesis** — single call to the configured provider; structured JSON
   output with: 90-second summary, who, last interactions, decisions, open loops,
   risks, N suggested questions (with confidence + door_type + ask_if_missing),
   and explicit gaps for things we couldn't find.
5. **Antahkarana post-processing** — Record outcome in Karma, consolidate the
   briefing into Chitta memory, reflect via Atman.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from brain.antahkarana.builder import build_stack
from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.contracts import Impression, Impulse, LayerID
from brain.antahkarana.loop import CognitiveLoop, CognitiveResult
from brain.antahkarana.stack import AntahkaranaStack
from brain.context_packs import ContextPackService
from brain.eval import generate_with_prompt
from brain.prompts import PromptStore
from brain.state import EventLog
from brain.time_policy import (
    format_human_datetime,
    parse_user_datetime,
)

from .schemas import (
    BriefingPack,
    CognitiveMeta,
    GapSuggestion,
    InteractionPoint,
    LiveSource,
    SuggestedQuestion,
)

if TYPE_CHECKING:
    from brain.apple.service import AppleIntegrationService
    from brain.providers import LLMProvider

log = logging.getLogger(__name__)
_PROMPT_STORE = PromptStore(allow_overrides=False)

# ── Antahkarana config tuned for briefing moments ────────────────────

_BRIEFING_SALIENCE_WEIGHTS = {
    "recency": 0.25,  # recent interactions matter most for briefings
    "relevance": 0.25,  # topic match
    "novelty": 0.05,  # repeat queries are fine (same person, different meeting)
    "urgency": 0.25,  # briefings are time-sensitive by definition
    "open_loop": 0.10,  # pending items
    "goal_align": 0.10,  # alignment with active goals
}


def _briefing_config() -> AntahkaranaConfig:
    """Antahkarana config optimized for pre-call briefing.

    Briefings are read-only synthesis — the extended Viveka checks
    (value alignment, precedent, consequence modeling, stakeholder impact)
    are disabled because they are designed for destructive/high-risk actions.
    The 4 core checks remain active.
    """
    return AntahkaranaConfig(
        enabled=True,
        manas_enabled=True,
        chitta_enhanced=True,
        ahamkara_enabled=True,
        buddhi_enhanced=True,
        karma_enabled=True,
        sankalpa_enabled=True,
        viveka_enabled=True,
        prana_enabled=True,
        dhyana_enabled=True,
        atman_enabled=True,
        sabha_enabled=False,
        cognitive_loop=True,
        salience_weights=_BRIEFING_SALIENCE_WEIGHTS,
        salience_threshold=0.10,  # briefing queries almost always pass
        preemption_threshold=0.90,
        confidence_threshold=0.20,  # willing to synthesize even with partial context
        max_oscillations=2,
        overload_threshold=100,
        # Briefings are read-only — disable extended Viveka
        viveka_value_alignment=False,
        viveka_precedent_check=False,
        viveka_consequence_modeling=False,
        viveka_stakeholder_impact=False,
    )


_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```")


def _clean_json_text(text: str) -> str:
    m = _JSON_FENCE_RE.search(text)
    if m:
        return m.group(1).strip()
    return text.strip()


def _parse_briefing_response(text: str) -> dict[str, Any]:
    try:
        return json.loads(_clean_json_text(text))
    except (json.JSONDecodeError, TypeError):
        return {}


# ── Apple enrichment helpers ─────────────────────────────────────────


def _fetch_apple_context(
    apple: "AppleIntegrationService",
    moment_prompt: str,
    person_name: str,
) -> tuple[list[str], list[LiveSource]]:
    """Pull live context from Apple Mail and Calendar.

    Returns (live_sections, live_sources) — text blocks for the LLM prompt
    and LiveSource metadata for the BriefingPack.
    """
    live_sections: list[str] = []
    live_sources: list[LiveSource] = []
    events: list[Any] = []

    def _render_live_datetime(value: Any) -> str:
        if value is None:
            return "-"
        if isinstance(value, str):
            parsed = parse_user_datetime(value, apple.settings)
            if parsed is not None:
                return format_human_datetime(parsed, apple.settings)
            return value
        return format_human_datetime(value, apple.settings)

    # ── Apple Calendar ───────────────────────────────────────────
    try:
        event_result = apple.list_upcoming_events(limit=5)
        events = event_result.events
        if events:
            lines = []
            for ev in events[:5]:
                attendees = ", ".join(
                    a.person.display_name or a.person.email or "?" for a in ev.attendees[:4]
                )
                loc = ev.location or "no location"
                lines.append(
                    f"- {ev.title} | {_render_live_datetime(ev.start_at)} | {loc} | {attendees}"
                )
            live_sections.append(
                "─── APPLE CALENDAR (local) ─────────────────────────────\n" + "\n".join(lines)
            )
            live_sources.append(
                LiveSource(
                    name="apple_calendar",
                    label="Apple Calendar",
                    items_fetched=len(events),
                    available=True,
                )
            )
        else:
            live_sources.append(
                LiveSource(
                    name="apple_calendar",
                    label="Apple Calendar",
                    items_fetched=0,
                    available=True,
                )
            )
    except Exception:
        live_sources.append(
            LiveSource(
                name="apple_calendar",
                label="Apple Calendar",
                items_fetched=0,
                available=False,
            )
        )

    # ── Apple Mail ───────────────────────────────────────────────
    # Use the local FTS5 index (search_local_mail_index) for instant
    # lookup — it queries a pre-built SQLite cache, no osascript needed.
    # Falls back to native search_mail only for targeted person-name
    # queries when the index returns nothing.
    # The index is scoped to the user's preferred account/mailbox from
    # settings (e.g. Exchange / AA-Mails-Me).
    try:
        messages: list[Any] = []
        query = person_name or moment_prompt
        account = (apple.settings.apple.preferred_mail_account_names or [None])[0]

        # Fast path: local FTS5 index (instant)
        try:
            index_result = apple.search_local_mail_index(
                query,
                account=account,
                limit=10,
            )
            messages = index_result.messages
        except Exception:
            pass  # index may not be built yet

        # Slow fallback: native osascript (only for person-name, skip generic)
        if not messages and person_name:
            try:
                mail_result = apple.search_mail(
                    person_name,
                    account=account,
                    limit=5,
                )
                messages = mail_result.messages
            except Exception as exc:
                log.debug("Native mail search fallback failed: %s", exc)

        if messages:
            lines = []
            for msg in messages[:10]:
                sender = msg.sender.display_name or msg.sender.email or "?"
                date = format_human_datetime(msg.received_at, apple.settings)
                lines.append(f"- [{date}] {sender}: {msg.subject} — {msg.body_preview[:120]}")
            live_sections.append(
                "─── APPLE MAIL (local) ─────────────────────────────────\n" + "\n".join(lines)
            )
            live_sources.append(
                LiveSource(
                    name="apple_mail",
                    label="Apple Mail",
                    items_fetched=len(messages),
                    available=True,
                )
            )
        else:
            live_sources.append(
                LiveSource(
                    name="apple_mail",
                    label="Apple Mail",
                    items_fetched=0,
                    available=True,
                )
            )
    except Exception as exc:
        log.warning("Apple Mail enrichment failed: %s", exc)
        live_sources.append(
            LiveSource(
                name="apple_mail",
                label="Apple Mail",
                items_fetched=0,
                available=False,
            )
        )

    # ── Apple Reminders ──────────────────────────────────────────
    try:
        reminders = apple.list_open_reminders(limit=5)
        if reminders:
            lines = []
            for r in reminders[:5]:
                due = format_human_datetime(r.due_at, apple.settings) if r.due_at else "no due date"
                lines.append(f"- {r.title} (due: {due})")
            live_sections.append(
                "─── APPLE REMINDERS (local) ────────────────────────────\n" + "\n".join(lines)
            )
            live_sources.append(
                LiveSource(
                    name="apple_reminders",
                    label="Apple Reminders",
                    items_fetched=len(reminders),
                    available=True,
                )
            )
    except Exception:
        pass  # reminders are supplementary, don't flag as unavailable

    return live_sections, live_sources


# ── Bridge ───────────────────────────────────────────────────────────


class AntahkaranaBriefingBridge:
    """Bridge that routes briefing moments through the Antahkarana cognitive stack.

    Mirrors the travel bridge pattern but tuned for pre-call/pre-meeting
    briefing: perception → attention → memory recall → reasoning → synthesis.

    Usage::

        bridge = AntahkaranaBriefingBridge(db_path)
        result = bridge.build(
            moment_prompt="Call with Alice in 10 minutes",
            pack_service=pack_service,
            event_log=event_log,
        )
    """

    def __init__(
        self,
        db_path: Path | str,
        *,
        config: AntahkaranaConfig | None = None,
    ) -> None:
        self._db_path = Path(db_path)
        self._config = config or _briefing_config()
        self._stack = build_stack(self._db_path, self._config)
        self._loop = CognitiveLoop(self._stack, self._config)

    @property
    def stack(self) -> AntahkaranaStack:
        return self._stack

    @property
    def config(self) -> AntahkaranaConfig:
        return self._config

    # ── Main entry point ──────────────────────────────────────────

    def build(
        self,
        moment_prompt: str,
        *,
        pack_service: ContextPackService,
        event_log: EventLog,
        provider: Optional["LLMProvider"] = None,
        apple_service: Optional["AppleIntegrationService"] = None,
        top_k: int = 20,
        num_questions: int = 7,
        include_llm: bool = True,
        person_name: str = "",
    ) -> BriefingPack:
        """Build a briefing pack with full Antahkarana cognitive processing.

        Three phases:
        1. Cognitive pre-processing (all 12 layers)
        2. Briefing build (vault + Apple + LLM)
        3. Cognitive post-processing (Karma + Chitta + Atman)
        """
        trace_id = uuid.uuid4().hex[:16]

        # ── Phase 1: Cognitive pre-processing ────────────────────
        payload = self._build_payload(moment_prompt, person_name)
        cognitive = self._loop.process(
            payload,
            trace_id=trace_id,
            priority=0.8,  # briefings are urgent (imminent meeting)
        )

        cognitive_meta = self._extract_cognitive_meta(trace_id, cognitive)

        if cognitive.blocked:
            return BriefingPack(
                intent=moment_prompt,
                summary_90s=f"Briefing blocked: {cognitive.block_reason}",
                cognitive=cognitive_meta,
            )

        # ── Phase 2: Build briefing content ──────────────────────

        # 2a. Vault retrieval
        pack = pack_service.build(
            intent=moment_prompt,
            top_k=top_k,
            web_mode="off",
            persist=False,
            include_plan=False,
        )

        facts_lines = []
        for f in pack.relevant_facts:
            facts_lines.append(f"[{f.anchor}] (score={f.score:.2f})\n{f.text[:600]}")
        facts_block = "\n\n".join(facts_lines) if facts_lines else "(No matching facts in vault.)"

        decisions_block = (
            "\n".join(d.title if hasattr(d, "title") else str(d) for d in pack.prior_decisions)
            or "(None)"
        )
        open_loops_block = "\n".join(pack.open_loops) or "(None)"
        vault_citations = [f.anchor for f in pack.relevant_facts]

        # 2b. Apple enrichment
        live_sections: list[str] = []
        live_sources: list[LiveSource] = []

        if apple_service is not None:
            apple_sections, apple_sources = _fetch_apple_context(
                apple_service, moment_prompt, person_name
            )
            live_sections.extend(apple_sections)
            live_sources.extend(apple_sources)

        live_block = "\n".join(live_sections) + "\n" if live_sections else ""

        # 2c. Inject cognitive insights into prompt
        cognitive_lines = []
        if cognitive_meta.memory_recalled:
            cognitive_lines.append("RECALLED MEMORIES:")
            for mem in cognitive_meta.memory_recalled[:5]:
                cognitive_lines.append(f"  - {mem}")
        if cognitive_meta.goal_alignment:
            cognitive_lines.append("ACTIVE GOALS:")
            for g in cognitive_meta.goal_alignment[:3]:
                title = g.get("title", str(g)) if isinstance(g, dict) else str(g)
                cognitive_lines.append(f"  - {title}")
        if cognitive_meta.identity_context:
            themes = cognitive_meta.identity_context.get("current_themes", "")
            if themes:
                cognitive_lines.append(f"USER CONTEXT: {themes}")

        cognitive_block = ""
        if cognitive_lines:
            cognitive_block = (
                "─── COGNITIVE CONTEXT (Antahkarana) ─────────────────────\n"
                + "\n".join(cognitive_lines)
                + "\n─────────────────────────────────────────────────────────\n"
            )

        # 2d. Retrieval-only path (no LLM)
        if not include_llm or not provider:
            pack_result = BriefingPack(
                intent=moment_prompt,
                summary_90s="(Run with LLM enabled for a synthesized briefing.)",
                who="",
                last_interactions=[],
                decisions=[
                    d.title if hasattr(d, "title") else str(d) for d in pack.prior_decisions
                ],
                open_loops=pack.open_loops,
                risks=[],
                suggested_questions=[],
                gaps=[],
                citations=vault_citations,
                live_sources=live_sources,
                cognitive=cognitive_meta,
            )
            return pack_result

        # 2e. LLM synthesis
        context_text = "\n\n".join(
            block
            for block in (
                facts_block,
                decisions_block,
                open_loops_block,
                live_block,
                cognitive_block,
            )
            if block.strip()
        )
        runtime = generate_with_prompt(
            provider,
            prompt_store=_PROMPT_STORE,
            prompt_id="ask_my_life.briefing",
            variables={
                "facts_block": facts_block,
                "decisions_block": decisions_block,
                "open_loops_block": open_loops_block,
                "live_block": live_block,
                "cognitive_block": cognitive_block,
                "intent": moment_prompt,
                "num_questions": num_questions,
            },
            tools=[],
            request_text=moment_prompt,
            context_text=context_text,
            callsite="ask_my_life.briefing",
            session_id=trace_id,
            trace_id=trace_id,
            event_log=event_log,
        )
        parsed = _parse_briefing_response(runtime.result.text or "{}")

        # 2f. Map to BriefingPack
        last_interactions = [
            InteractionPoint(
                when=item.get("when", ""),
                summary=item.get("summary", ""),
                source_anchor=item.get("source_anchor"),
            )
            for item in parsed.get("last_interactions", [])[:5]
        ]
        suggested_questions = [
            SuggestedQuestion(
                question=q.get("question", ""),
                confidence=q.get("confidence", "medium"),
                source_anchor=q.get("source_anchor"),
                ask_if_missing=bool(q.get("ask_if_missing")),
                door_type=q.get("door_type", "unknown"),
            )
            for q in parsed.get("suggested_questions", [])[:num_questions]
        ]
        gaps = [
            GapSuggestion(
                topic=g.get("topic", ""),
                suggested_question=g.get("suggested_question", ""),
                reason=g.get("reason", "No relevant content found in your notes."),
            )
            for g in parsed.get("gaps", [])
        ]
        citations_out = list(dict.fromkeys(vault_citations + parsed.get("citations", [])))

        briefing = BriefingPack(
            intent=moment_prompt,
            summary_90s=parsed.get("summary_90s", ""),
            who=parsed.get("who", ""),
            last_interactions=last_interactions,
            decisions=parsed.get("decisions", [])
            or [d.title if hasattr(d, "title") else str(d) for d in pack.prior_decisions],
            open_loops=parsed.get("open_loops", []) or pack.open_loops,
            risks=parsed.get("risks", []),
            suggested_questions=suggested_questions,
            gaps=gaps,
            citations=citations_out,
            live_sources=live_sources,
            cognitive=cognitive_meta,
        )

        # ── Phase 3: Cognitive post-processing ──────────────────
        self._cognitive_postprocess(
            trace_id=trace_id,
            moment_prompt=moment_prompt,
            person_name=person_name,
            briefing=briefing,
            cognitive=cognitive,
        )

        # ── Log the event ────────────────────────────────────────
        event_log.log_event(
            event_type="ask_my_life.briefing_built",
            actor="agent",
            inputs={
                "intent": moment_prompt,
                "top_k": top_k,
                "live_sources": [s.name for s in live_sources if s.available],
                "trace_id": trace_id,
            },
            outputs={
                "fact_count": len(pack.relevant_facts),
                "questions_count": len(suggested_questions),
                "gaps_count": len(gaps),
                "live_items": sum(s.items_fetched for s in live_sources),
                "cognitive_confidence": cognitive_meta.confidence,
                "cognitive_strategy": cognitive_meta.strategy,
            },
            status="completed",
        )

        return briefing

    # ── Payload construction ──────────────────────────────────────

    def _build_payload(self, moment_prompt: str, person_name: str) -> dict[str, Any]:
        """Build an Antahkarana-compatible payload for the briefing moment."""
        return {
            "content": moment_prompt,
            "raw_text": moment_prompt,
            "source_type": "cli",
            "domain": "briefing",
            # Viveka-compatible: briefings are read-only
            "destructive": False,
            "sources": ["vault", "apple_mail", "apple_calendar"],
            "confidence": 0.7,
            "action_type": "briefing_build",
            # Briefing-specific context
            "briefing_context": {
                "moment_prompt": moment_prompt,
                "person_name": person_name,
            },
        }

    # ── Extract cognitive metadata ────────────────────────────────

    def _extract_cognitive_meta(self, trace_id: str, cognitive: CognitiveResult) -> CognitiveMeta:
        """Extract per-layer insights into CognitiveMeta."""
        meta = CognitiveMeta(
            trace_id=trace_id,
            confidence=cognitive.confidence,
            strategy=(cognitive.plan or {}).get("strategy", ""),
            blocked=cognitive.blocked,
            block_reason=cognitive.block_reason,
            impression_count=len(cognitive.impressions),
        )

        for imp in cognitive.impressions:
            residue = imp.residue or {}

            if imp.layer == LayerID.MANAS:
                meta.salience_score = residue.get("score", residue.get("salience", 0.0))

            elif imp.layer == LayerID.AHAMKARA:
                meta.identity_context = residue.get("identity_context", {})

            elif imp.layer == LayerID.SANKALPA:
                goals = residue.get("goals", residue.get("active_goals", []))
                if isinstance(goals, list):
                    meta.goal_alignment = goals

            elif imp.layer == LayerID.BUDDHI:
                # Don't overwrite — keep the first (main) Buddhi judgment
                if not meta.strategy:
                    meta.strategy = residue.get("strategy", "")

            elif imp.layer == LayerID.VIVEKA:
                meta.ethics_verdict = residue

            elif imp.layer == LayerID.CHITTA:
                recalled = residue.get("memories", residue.get("recalled", []))
                if isinstance(recalled, list) and recalled:
                    meta.memory_recalled = [
                        str(m.get("content", m) if isinstance(m, dict) else m) for m in recalled
                    ]

        return meta

    # ── Post-processing (Karma → Chitta → Atman) ─────────────────

    def _cognitive_postprocess(
        self,
        *,
        trace_id: str,
        moment_prompt: str,
        person_name: str,
        briefing: BriefingPack,
        cognitive: CognitiveResult,
    ) -> None:
        """Record outcome in Karma, consolidate in Chitta, reflect via Atman."""

        # ── Karma: record the briefing action ────────────────────
        if LayerID.KARMA in self._stack.registered_layers:
            karma_payload = {
                "content": moment_prompt,
                "action_type": "briefing_build",
                "input_summary": moment_prompt,
                "output_summary": briefing.summary_90s[:200],
                "confidence": cognitive.confidence,
                "outcome": "success" if briefing.suggested_questions else "partial",
                "question_count": len(briefing.suggested_questions),
                "gap_count": len(briefing.gaps),
                "destructive": False,
                "sources": ["vault", "apple_mail", "apple_calendar"],
            }
            karma_imp = self._send(
                LayerID.BUDDHI, LayerID.KARMA, "execute", karma_payload, trace_id, 0.5
            )
            briefing.cognitive.karma_id = karma_imp.residue.get("action_id")

        # ── Chitta: consolidate briefing into episodic memory ────
        if LayerID.CHITTA in self._stack.registered_layers:
            memory_content = f"Briefing for: {moment_prompt}"
            if person_name:
                memory_content += f" (person: {person_name})"
            memory_content += f" | {len(briefing.suggested_questions)} questions"
            memory_content += f" | confidence={cognitive.confidence:.2f}"

            chitta_payload = {
                "content": memory_content,
                "store_type": "episodic",
                "importance": min(1.0, 0.5 + cognitive.confidence * 0.3),
                "metadata": {
                    "domain": "briefing",
                    "person": person_name,
                    "moment": moment_prompt[:100],
                    "question_count": len(briefing.suggested_questions),
                },
            }
            self._send(LayerID.KARMA, LayerID.CHITTA, "consolidate", chitta_payload, trace_id, 0.5)

        # ── Atman: meta-cognitive reflection ─────────────────────
        if LayerID.ATMAN in self._stack.registered_layers:
            reflect_payload = {
                "trace_id": trace_id,
                "impression_count": briefing.cognitive.impression_count,
                "confidence": cognitive.confidence,
                "briefing_success": bool(briefing.suggested_questions),
            }
            atman_imp = self._send(
                LayerID.ATMAN, LayerID.ATMAN, "reflect", reflect_payload, trace_id, 0.3
            )
            briefing.cognitive.atman_report = atman_imp.residue

    # ── Recall memories about a person/topic ──────────────────────

    def recall_memories(self, query: str, *, top_k: int = 5) -> list[dict[str, Any]]:
        """Recall briefing-related memories from Chitta."""
        if LayerID.CHITTA not in self._stack.registered_layers:
            return []

        recall_payload = {
            "query": query,
            "store_types": ["episodic", "semantic"],
            "min_strength": 0.1,
            "top_k": top_k,
        }
        trace_id = uuid.uuid4().hex[:16]
        imp = self._send(LayerID.MANAS, LayerID.CHITTA, "recall", recall_payload, trace_id, 0.3)
        return imp.residue.get("memories", [])

    # ── Stack health ──────────────────────────────────────────────

    def health(self) -> dict[str, Any]:
        """Return health of the Antahkarana briefing stack."""
        h = self._stack.health()
        h["bridge"] = "antahkarana_briefing"
        h["briefing_config"] = {
            "salience_weights": self._config.salience_weights,
            "salience_threshold": self._config.salience_threshold,
            "confidence_threshold": self._config.confidence_threshold,
        }
        return h

    # ── Helpers ───────────────────────────────────────────────────

    def _send(
        self,
        source: LayerID,
        target: LayerID,
        kind: str,
        payload: dict[str, Any],
        trace_id: str,
        priority: float,
    ) -> Impression:
        impulse = Impulse(
            source=source,
            target=target,
            kind=kind,
            payload=payload,
            trace_id=trace_id,
            priority=priority,
        )
        return self._stack.send(impulse, None)


# ── Backward-compatible wrapper ──────────────────────────────────────


class AskMyLifeService:
    """Backward-compatible entry point.

    Wraps ``AntahkaranaBriefingBridge`` for callers that expect the old
    constructor signature. New code should use the bridge directly.
    """

    def __init__(
        self,
        pack_service: ContextPackService,
        event_log: EventLog,
        provider: Optional["LLMProvider"] = None,
        apple_service: Optional["AppleIntegrationService"] = None,
        *,
        db_path: Path | str | None = None,
    ):
        self.pack_service = pack_service
        self.event_log = event_log
        self.provider = provider
        self.apple_service = apple_service

        # Resolve DB path for Antahkarana stack
        if db_path is None:
            try:
                from brain.config import get_settings

                db_path = get_settings().paths.antahkarana_db_path
            except Exception:
                db_path = Path("antahkarana.db")

        self._bridge = AntahkaranaBriefingBridge(db_path)

    def build(
        self,
        moment_prompt: str,
        *,
        top_k: int = 20,
        num_questions: int = 7,
        include_llm: bool = True,
        person_name: str = "",
        extra_live_sections: list[str] | None = None,
        extra_live_sources: list[LiveSource] | None = None,
    ) -> BriefingPack:
        """Build a briefing pack for the moment."""
        return self._bridge.build(
            moment_prompt,
            pack_service=self.pack_service,
            event_log=self.event_log,
            provider=self.provider,
            apple_service=self.apple_service,
            top_k=top_k,
            num_questions=num_questions,
            include_llm=include_llm,
            person_name=person_name,
        )
