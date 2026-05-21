"""Buddhi — reasoning engine (LayerHandler implementation)."""

from __future__ import annotations

import json
from typing import Any

from brain.antahkarana.buddhi.change_detector import ChangeDetector
from brain.antahkarana.buddhi.confidence import ConfidenceCalibrator
from brain.antahkarana.buddhi.contradiction import ContradictionDetector
from brain.antahkarana.buddhi.cost_benefit import ActionOption, CostBenefitAnalyzer
from brain.antahkarana.buddhi.decision_memo import DecisionMemoGenerator
from brain.antahkarana.buddhi.decision_seed import fetch_past_alternatives
from brain.antahkarana.buddhi.models import BuddhiPlan
from brain.antahkarana.buddhi.multi_hypothesis import ArenaResult, HypothesisArena
from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.contracts import Impression, Impulse, LayerID
from brain.antahkarana.prompting import complete_json_prompt


class BuddhiEngine:
    """Deterministic reasoning layer: confidence calibration + contradiction detection."""

    layer_id = LayerID.BUDDHI

    def __init__(
        self,
        config: AntahkaranaConfig | None = None,
        confidence_calibrator: ConfidenceCalibrator | None = None,
        contradiction_detector: ContradictionDetector | None = None,
        change_detector: ChangeDetector | None = None,
        cost_benefit_analyzer: CostBenefitAnalyzer | None = None,
        decision_memo_generator: DecisionMemoGenerator | None = None,
        karma_ledger: Any = None,
        decision_store: Any = None,
        db_path: Any = None,
    ) -> None:
        self._config = config or AntahkaranaConfig()
        self._calibrator = confidence_calibrator or ConfidenceCalibrator()
        self._detector = contradiction_detector or ContradictionDetector()
        self._change_detector = change_detector or ChangeDetector()
        self._cost_benefit = cost_benefit_analyzer or CostBenefitAnalyzer()
        self._memo_gen = decision_memo_generator or DecisionMemoGenerator()
        self._karma = karma_ledger
        # Gap #3: decision history → Buddhi strategy seeding
        self._decision_store = decision_store
        # Slice 4: multi-hypothesis arena (lazy init on first use)
        self._arena: HypothesisArena | None = None
        # Slice 6: domain capability tracker (lazy init)
        self._capability_db_path: str | None = None
        # Deep-think persistence (round 2)
        self._db_path: str | None = str(db_path) if db_path else None

    @classmethod
    def from_config(
        cls,
        config: AntahkaranaConfig,
        karma_ledger: Any = None,
        decision_store: Any = None,
        db_path: Any = None,
    ) -> BuddhiEngine:
        """Factory: build a BuddhiEngine from config with default sub-components."""
        return cls(
            config=config,
            confidence_calibrator=ConfidenceCalibrator(),
            contradiction_detector=ContradictionDetector(),
            change_detector=ChangeDetector(),
            cost_benefit_analyzer=CostBenefitAnalyzer(),
            decision_memo_generator=DecisionMemoGenerator(),
            karma_ledger=karma_ledger,
            decision_store=decision_store,
            db_path=db_path,
        )

    # ------------------------------------------------------------------
    # LayerHandler protocol
    # ------------------------------------------------------------------

    def handle(self, impulse: Impulse, ctx: Any = None) -> Impression:
        """Assess context quality and produce a reasoning plan."""
        payload = impulse.payload or {}
        context_items: list[dict] = (
            payload.get("context_items")
            or payload.get("working_memory", {}).get("context_items", [])
            or payload.get("context", [])
        )
        previous_context_items: list[dict] = (
            payload.get("previous_context_items")
            or payload.get("working_memory", {}).get("previous_context_items", [])
            or []
        )
        identity_context: dict = payload.get("identity_context", {})
        active_goals: list[str] = payload.get("active_goals", []) or []
        pending_actions: list[dict[str, Any]] = payload.get("pending_actions", []) or []
        query = payload.get("query") or payload.get("content") or ""

        # Run sub-components
        assessment = self._calibrator.assess(context_items)
        contradictions = self._detector.find(context_items)
        change_report = self._build_change_report(previous_context_items, context_items)
        karma_regrets = self._karma_items("get_regrets")
        karma_lessons = self._karma_items("get_lessons")

        # Update assessment flag
        assessment.has_contradictions = len(contradictions) > 0

        threshold = self._config.confidence_threshold

        # Decide strategy
        if assessment.score < threshold:
            strategy = "search_more"
            outcome = "deferred"
            steps = ["retrieve additional context", "re-assess confidence"]
        elif contradictions:
            strategy = "synthesize"
            outcome = "accepted"
            steps = ["resolve contradictions", "synthesize answer"]
        else:
            strategy = "direct_answer"
            outcome = "accepted"
            steps = ["generate answer from context"]

        cost_benefit = self._build_cost_benefit(
            payload=payload,
            steps=steps,
            confidence=assessment.score,
            contradictions=contradictions,
            karma_regrets=karma_regrets,
        )

        # Gap #3: seed Buddhi with past decision alternatives
        past_alternatives = self._fetch_decision_seed(query)

        prompt_invocation = complete_json_prompt(
            "antahkarana.buddhi.reasoning",
            variables={
                "query": query,
                "context_items_json": json.dumps(context_items, default=str),
                "active_goals_json": json.dumps(active_goals, default=str),
                "pending_actions_json": json.dumps(pending_actions, default=str),
                "confidence": f"{assessment.score:.4f}",
                "contradictions_json": json.dumps(
                    [
                        {
                            "kind": item.kind,
                            "item_a": item.item_a,
                            "item_b": item.item_b,
                            "description": item.description,
                        }
                        for item in contradictions
                    ],
                    default=str,
                ),
                "change_report_json": json.dumps(change_report, default=str),
                "karma_regrets_json": json.dumps(
                    [self._karma_entry_to_dict(entry) for entry in karma_regrets],
                    default=str,
                ),
                "karma_lessons_json": json.dumps(
                    [self._karma_entry_to_dict(entry) for entry in karma_lessons],
                    default=str,
                ),
                "past_alternatives_json": json.dumps(past_alternatives, default=str),
            },
            ctx=ctx,
        )
        prompt_response = prompt_invocation.response or {}
        llm_enriched = bool(prompt_response)
        llm_status = (
            "enriched"
            if llm_enriched
            else ("raw_unparsed" if prompt_invocation.raw_text else "unavailable")
        )
        prompt_strategy = str(prompt_response.get("strategy", "")).strip()
        if prompt_strategy in {"direct_answer", "search_more", "synthesize"}:
            strategy = prompt_strategy
            outcome = "deferred" if strategy == "search_more" else "accepted"
        prompt_conf_adj = max(
            -0.15,
            min(0.15, float(prompt_response.get("confidence_adjustment", 0.0) or 0.0)),
        )
        # Slice 6: apply domain-specific capability adjustment
        domain_adj = self._domain_confidence_adjustment(query)
        assessment.score = min(1.0, max(0.0, assessment.score + prompt_conf_adj + domain_adj))

        best_next_action = self._best_next_action(strategy, query, contradictions)
        if strategy != "search_more" and cost_benefit.get("best"):
            best_next_action = str(cost_benefit["best"])
        llm_answer = str(prompt_response.get("answer") or "").strip()
        focus_resolution: dict[str, Any] | None = None
        if BuddhiEngine._is_focus_query(query):
            focus_resolution = BuddhiEngine._focus_query_resolution(
                active_goals=active_goals,
                identity_context=identity_context,
                pending_actions=pending_actions,
                llm_answer=llm_answer,
            )
            answer = str(focus_resolution["answer"])
        else:
            answer = self._answer(
                strategy,
                query,
                context_items,
                contradictions,
                active_goals=active_goals,
                identity_context=identity_context,
                pending_actions=pending_actions,
                llm_answer=llm_answer,
            )

        if focus_resolution and focus_resolution.get("bounded_focus"):
            strategy = "direct_answer"
            outcome = "accepted"
            best_next_action = str(focus_resolution.get("best_next_action") or best_next_action)

        decision_memo = self._build_decision_memo(
            query=query or "Current focus",
            strategy=strategy,
            confidence=assessment.score,
            steps=steps,
            contradictions=contradictions,
            karma_lessons=karma_lessons,
            options_payload=cost_benefit.get("ranked", []),
            ctx=ctx,
        )
        if focus_resolution and focus_resolution.get("bounded_focus"):
            decision_memo = BuddhiEngine._focus_decision_memo(
                query=query,
                primary_goal=str(focus_resolution.get("primary_goal") or ""),
                primary_action=str(focus_resolution.get("primary_action") or ""),
                confidence=assessment.score,
            )
        plan = BuddhiPlan(
            strategy=strategy,
            confidence=assessment.score,
            steps=steps,
            contradictions=contradictions,
            identity_context=identity_context,
            change_report=change_report,
            cost_benefit=cost_benefit,
            decision_memo=decision_memo,
        )

        return Impression(
            impulse_id=impulse.impulse_id,
            layer=self.layer_id,
            outcome=outcome,
            residue={
                "plan": {
                    "strategy": plan.strategy,
                    "confidence": plan.confidence,
                    "llm_status": llm_status,
                    "steps": plan.steps,
                    "contradictions": [
                        {
                            "kind": c.kind,
                            "item_a": c.item_a,
                            "item_b": c.item_b,
                            "description": c.description,
                        }
                        for c in plan.contradictions
                    ],
                    "identity_context": plan.identity_context,
                    "change_report": plan.change_report,
                    "cost_benefit": plan.cost_benefit,
                    "decision_memo": plan.decision_memo,
                },
                "assessment": {
                    "score": assessment.score,
                    "source_count": assessment.source_count,
                    "has_contradictions": assessment.has_contradictions,
                    "gaps": assessment.gaps,
                    "staleness_days": assessment.staleness_days,
                },
                "confidence": assessment.score,
                "best_next_action": best_next_action,
                "decision": strategy,
                "answer": answer,
                "change_report": plan.change_report,
                "cost_benefit": plan.cost_benefit,
                "decision_memo": plan.decision_memo,
                "reasoning": (
                    "bounded_focus_selector"
                    if focus_resolution and focus_resolution.get("bounded_focus")
                    else prompt_response.get("reasoning")
                ),
                "gaps": prompt_response.get("gaps", []),
                "risks": prompt_response.get("risks", []),
                "llm_status": llm_status,
                "llm_enriched": llm_enriched,
                "prompt_id": prompt_invocation.prompt_id,
                "prompt_render_hash": prompt_invocation.render_hash,
                "output_summary": answer or best_next_action,
                "sources": [item.get("source") for item in context_items if item.get("source")],
            },
            confidence=assessment.score,
        )

    def evaluate_hypotheses(
        self,
        query: str,
        hypotheses: list[str],
        *,
        context_items: list[dict[str, Any]] | None = None,
        ctx: Any = None,
        narrative: dict[str, Any] | None = None,
    ) -> ArenaResult | None:
        """Run multi-hypothesis tournament if enabled (Slice 4).

        When ``buddhi_deep_think_enabled`` is also on, the arena will fire
        Opus-4.7 extended-thinking judgments on the hardest cases, anchored
        in the Witness/Sakshi narrative (theme, tensions, alignment_focus).

        Returns None when ``buddhi_multi_hypothesis_enabled`` is False or
        ``hypotheses`` is empty.
        """
        if not self._config.buddhi_multi_hypothesis_enabled or not hypotheses:
            return None
        if self._arena is None:
            self._arena = HypothesisArena(
                self._config,
                calibrator=self._calibrator,
                contradiction_detector=self._detector,
                karma_ledger=self._karma,
                db_path=self._db_path,
            )
        return self._arena.evaluate(
            query,
            hypotheses,
            context_items=context_items,
            ctx=ctx,
            narrative=narrative,
        )

    def health(self) -> dict[str, Any]:
        """Return health/status information."""
        return {
            "layer": self.layer_id.value,
            "confidence_threshold": self._config.confidence_threshold,
            "max_oscillations": self._config.max_oscillations,
            "multi_hypothesis": self._config.buddhi_multi_hypothesis_enabled,
        }

    @staticmethod
    def _best_next_action(
        strategy: str,
        query: str,
        contradictions: list[Any],
    ) -> str:
        if strategy == "search_more":
            return f"Gather more evidence for: {query or 'current focus'}"
        if contradictions:
            return "Resolve conflicting evidence before committing to an answer"
        return f"Proceed with the current line of reasoning for: {query or 'current focus'}"

    @staticmethod
    def _answer(
        strategy: str,
        query: str,
        context_items: list[dict[str, Any]],
        contradictions: list[Any],
        *,
        active_goals: list[str] | None = None,
        identity_context: dict[str, Any] | None = None,
        pending_actions: list[dict[str, Any]] | None = None,
        llm_answer: str = "",
    ) -> str:
        if contradictions:
            return "Conflicting evidence detected; synthesize before finalizing."
        if strategy == "search_more":
            return "More context is required before making a reliable decision."
        if BuddhiEngine._is_focus_query(query):
            resolution = BuddhiEngine._focus_query_resolution(
                active_goals=active_goals or [],
                identity_context=identity_context or {},
                pending_actions=pending_actions or [],
                llm_answer=llm_answer,
            )
            return str(resolution["answer"])
        if llm_answer:
            return llm_answer
        if context_items:
            substantive_items = [
                item for item in context_items if str(item.get("source") or "").strip() != "focus"
            ]
            if substantive_items:
                for item in substantive_items:
                    source_text = str(item.get("content") or "").strip()
                    if not source_text:
                        continue
                    query_words = set(query.lower().split())
                    source_words = set(source_text.lower().split())
                    overlap = len(query_words & source_words) / max(len(query_words), 1)
                    if overlap >= 0.25 and source_text.lower() != query.strip().lower():
                        return source_text

                summary = BuddhiEngine._summarize_context(substantive_items)
                if summary:
                    return summary

            return "Related context found — ingest more vault documents or use an LLM provider for synthesis."  # noqa: E501
        return "No relevant context found — ingest vault documents (sb ingest <path>) to improve answers."  # noqa: E501

    @staticmethod
    def _focus_query_resolution(
        *,
        active_goals: list[str],
        identity_context: dict[str, Any],
        pending_actions: list[dict[str, Any]],
        llm_answer: str,
    ) -> dict[str, Any]:
        goals = BuddhiEngine._filter_focus_goals(active_goals)
        themes = BuddhiEngine._dedupe_texts(identity_context.get("current_themes", []) or [])
        values = BuddhiEngine._dedupe_texts(identity_context.get("values", []) or [])
        primary_action = BuddhiEngine._select_focus_action(pending_actions)
        primary_goal = BuddhiEngine._select_focus_goal(goals, themes)

        parts: list[str] = []
        if primary_goal:
            parts.append(f"Focus first on {primary_goal}.")
        elif primary_action:
            parts.append(f"Focus first on {primary_action}.")
        elif goals:
            parts.append(f"Focus first on {goals[0]}.")
        if primary_goal and primary_action:
            parts.append(f"Protect that work by fixing {primary_action}.")
        if themes:
            parts.append(f"Bias toward work that advances {themes[0]}.")
        if values:
            parts.append(f"Use {values[0]} as the decision filter for tradeoffs today.")
        base_answer = " ".join(parts).strip()

        if llm_answer and (
            (not primary_goal and not primary_action)
            or BuddhiEngine._llm_focus_answer_matches(
                llm_answer,
                primary_goal=primary_goal,
                primary_action=primary_action,
            )
        ):
            return {
                "answer": llm_answer,
                "bounded_focus": False,
                "primary_goal": primary_goal,
                "primary_action": primary_action,
                "best_next_action": primary_goal or primary_action,
            }
        return {
            "answer": base_answer,
            "bounded_focus": True,
            "primary_goal": primary_goal,
            "primary_action": primary_action,
            "best_next_action": primary_goal or primary_action,
        }

    @staticmethod
    def _is_focus_query(query: str) -> bool:
        query_lc = query.lower()
        return any(token in query_lc for token in ("focus", "today", "priority", "prioritize"))

    @staticmethod
    def _summarize_context(context_items: list[dict[str, Any]]) -> str:
        snippets: list[str] = []
        for item in context_items:
            text = str(item.get("content") or "").strip()
            source = str(item.get("source") or "").strip()
            if not text or source == "focus":
                continue
            snippets.append(text[:140])
            if len(snippets) >= 2:
                break
        if not snippets:
            return ""
        if len(snippets) == 1:
            return snippets[0]
        return f"{snippets[0]} {snippets[1]}"

    @staticmethod
    def _dedupe_texts(values: list[Any]) -> list[str]:
        seen: set[str] = set()
        result: list[str] = []
        for value in values:
            text = " ".join(str(value).split()).strip()
            if not text:
                continue
            key = text.lower()
            if key in seen:
                continue
            seen.add(key)
            result.append(text)
        return result

    @staticmethod
    def _filter_focus_goals(values: list[Any]) -> list[str]:
        goals = BuddhiEngine._dedupe_texts(values)
        filtered = [
            goal
            for goal in goals
            if not goal.lower().startswith("[autotune]")
            and "improve repl_prompt" not in goal.lower()
            and "improve vault_retrieval" not in goal.lower()
        ]
        return filtered or goals

    @staticmethod
    def _select_focus_goal(goals: list[str], themes: list[str]) -> str:
        if not goals:
            return ""

        theme_words = {word for theme in themes for word in theme.lower().split() if len(word) >= 4}

        def _score(goal: str) -> tuple[float, float, float]:
            goal_lc = goal.lower()
            goal_words = {word for word in goal_lc.split() if len(word) >= 4}
            theme_overlap = len(goal_words & theme_words)
            positive = (
                1.0
                if any(word in goal_lc for word in ("ship", "launch", "deliver", "release"))
                else 0.0
            )
            penalty = 1.0 if goal_lc.startswith("avoid ") else 0.0
            return (theme_overlap, positive, -penalty)

        return max(goals, key=_score)

    @staticmethod
    def _select_focus_action(pending_actions: list[dict[str, Any]]) -> str:
        if not pending_actions:
            return ""

        for action in pending_actions:
            description = " ".join(str(action.get("description") or "").split()).strip()
            if not description:
                continue
            if description.lower().startswith("corrective:"):
                description = description.split(":", 1)[1].strip()
            if description.lower().startswith("avoid "):
                description = description[6:].strip()
            for marker in ("; instead", ";", " when ", " so that "):
                if marker in description:
                    description = description.split(marker, 1)[0].strip()
                    break
            return description.rstrip(".")
        return ""

    @staticmethod
    def _llm_focus_answer_matches(
        llm_answer: str,
        *,
        primary_goal: str,
        primary_action: str,
    ) -> bool:
        llm_lc = llm_answer.lower()
        if primary_goal and primary_goal.lower() in llm_lc:
            return True
        if primary_action:
            action_tokens = [token for token in primary_action.lower().split() if len(token) >= 5][
                :4
            ]
            if action_tokens and all(token in llm_lc for token in action_tokens[:2]):
                return True
        return False

    @staticmethod
    def _focus_decision_memo(
        *,
        query: str,
        primary_goal: str,
        primary_action: str,
        confidence: float,
    ) -> str:
        lines = [f"# Decision: {query or 'Current focus'}", ""]
        lines.append("## Context")
        if primary_goal:
            lines.append(f"The highest-value execution target is {primary_goal}.")
        if primary_action:
            lines.append(f"The main supporting risk to address is {primary_action}.")
        lines.append("")
        lines.append("## Recommendation")
        if primary_goal:
            lines.append(f"Focus first on {primary_goal}.")
        if primary_action:
            lines.append(f"Protect that work by fixing {primary_action}.")
        lines.append("")
        lines.append(f"**Confidence:** {confidence:.0%}")
        return "\n".join(lines)

    def _build_change_report(
        self,
        old_items: list[dict[str, Any]],
        new_items: list[dict[str, Any]],
    ) -> dict[str, Any]:
        if not self._config.buddhi_change_detection or not old_items:
            return {}

        report = self._change_detector.diff(old_items, new_items)
        return {
            "added": report.added,
            "removed": report.removed,
            "modified": report.modified,
            "change_count": report.change_count,
            "has_changes": report.has_changes,
        }

    def _karma_items(self, attr: str) -> list[Any]:
        if self._karma is None:
            return []

        getter = getattr(self._karma, attr, None)
        if getter is None:
            return []

        try:
            items = getter()
        except Exception:
            return []
        return list(items or [])

    def _build_cost_benefit(
        self,
        *,
        payload: dict[str, Any],
        steps: list[str],
        confidence: float,
        contradictions: list[Any],
        karma_regrets: list[Any],
    ) -> dict[str, Any]:
        if not self._config.buddhi_cost_benefit:
            return {}

        options = self._action_options(
            payload=payload,
            steps=steps,
            confidence=confidence,
            contradictions=contradictions,
        )
        if not options:
            return {}

        analysis = self._cost_benefit.analyze(options, karma_regrets=karma_regrets)
        return {
            "best": analysis.best.name if analysis.best is not None else None,
            "best_score": analysis.best_score,
            "ranked": [
                {
                    "name": option.name,
                    "score": score,
                    "benefit": option.benefit,
                    "risk": option.risk,
                }
                for score, option in analysis.ranked
            ],
        }

    def _build_decision_memo(
        self,
        *,
        query: str,
        strategy: str,
        confidence: float,
        steps: list[str],
        contradictions: list[Any],
        karma_lessons: list[Any],
        options_payload: list[dict[str, Any]],
        ctx: Any = None,
    ) -> str:
        if not self._config.buddhi_decision_memos:
            return ""

        prompt_invocation = complete_json_prompt(
            "antahkarana.buddhi.decision_memo",
            variables={
                "query": query,
                "strategy": strategy,
                "confidence": f"{confidence:.4f}",
                "options_json": json.dumps(options_payload, default=str),
                "contradictions_json": json.dumps(
                    [
                        {
                            "kind": item.kind,
                            "item_a": item.item_a,
                            "item_b": item.item_b,
                            "description": item.description,
                        }
                        for item in contradictions
                    ],
                    default=str,
                ),
                "karma_lessons_json": json.dumps(
                    [self._karma_entry_to_dict(entry) for entry in karma_lessons],
                    default=str,
                ),
            },
            ctx=ctx,
        )
        if prompt_invocation.raw_text.strip():
            return prompt_invocation.raw_text.strip()

        memo = self._memo_gen.generate(
            query,
            {
                "strategy": strategy,
                "confidence": confidence,
                "steps": steps,
                "contradictions": contradictions,
            },
            karma_lessons=karma_lessons,
        )
        return memo.render()

    def set_capability_db(self, db_path: str) -> None:
        """Provide a DB path for domain capability lookups (Slice 6)."""
        self._capability_db_path = db_path

    def _domain_confidence_adjustment(self, query: str) -> float:
        """Return per-domain confidence adjustment from capability tracker (Slice 6)."""
        if (
            not self._config.ahamkara_capability_feed_buddhi
            or not self._capability_db_path
            or not query.strip()
        ):
            return 0.0
        try:
            from brain.antahkarana.ahamkara.capability_tracker import DomainCapabilityTracker

            # Infer domain from query keywords (simple heuristic)
            domain = self._infer_domain(query)
            tracker = DomainCapabilityTracker(self._capability_db_path)
            return tracker.domain_adjustment(domain)
        except Exception:
            return 0.0

    @staticmethod
    def _infer_domain(query: str) -> str:
        """Map query keywords to a broad domain label."""
        q = query.lower()
        _DOMAIN_KEYWORDS: list[tuple[str, list[str]]] = [
            ("architecture", ["architect", "design", "refactor", "migration", "microservice"]),
            ("security", ["security", "auth", "token", "encrypt", "vulnerability"]),
            ("data", ["database", "query", "schema", "sql", "data"]),
            ("deployment", ["deploy", "kubernetes", "docker", "ci", "pipeline"]),
            ("finance", ["budget", "cost", "revenue", "financial", "spend"]),
        ]
        for domain, keywords in _DOMAIN_KEYWORDS:
            if any(kw in q for kw in keywords):
                return domain
        return "general"

    def _fetch_decision_seed(self, query: str) -> list[dict[str, Any]]:
        """Return past decision alternatives from RuntimeDecisionStore (Gap #3)."""
        if (
            not self._config.buddhi_decision_seed_enabled
            or self._decision_store is None
            or not query.strip()
        ):
            return []
        try:
            return fetch_past_alternatives(query, self._decision_store)
        except Exception:
            return []

    @staticmethod
    def _karma_entry_to_dict(entry: Any) -> dict[str, Any]:
        if isinstance(entry, dict):
            return entry
        return {
            "action_type": getattr(entry, "action_type", ""),
            "lesson": getattr(entry, "lesson", None),
            "outcome": getattr(entry, "outcome", None),
            "regret": getattr(entry, "regret", None),
            "confidence": getattr(entry, "confidence", None),
        }

    @staticmethod
    def _action_options(
        *,
        payload: dict[str, Any],
        steps: list[str],
        confidence: float,
        contradictions: list[Any],
    ) -> list[ActionOption]:
        raw_options = payload.get("options")
        if not raw_options:
            raw_options = [{"name": step} for step in steps]

        default_risk = 0.6 if contradictions else 0.2
        options: list[ActionOption] = []
        for raw in raw_options:
            if isinstance(raw, dict):
                name = str(
                    raw.get("name")
                    or raw.get("action")
                    or raw.get("label")
                    or raw.get("step")
                    or ""
                ).strip()
                if not name:
                    continue
                benefit = float(raw.get("benefit", confidence))
                risk = float(raw.get("risk", default_risk))
            else:
                name = str(raw).strip()
                if not name:
                    continue
                benefit = confidence
                risk = default_risk
            options.append(
                ActionOption(
                    name=name,
                    benefit=max(0.0, min(1.0, benefit)),
                    risk=max(0.0, min(1.0, risk)),
                )
            )
        return options
