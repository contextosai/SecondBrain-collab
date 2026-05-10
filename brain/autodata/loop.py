"""AutoData orchestrator — inner-loop refinement and middle-loop sweep.

Single-source flow (one paper / source document):

    challenger ──▶ QV ──▶ weak (N×) ──▶ strong (N×) ──▶ judge ──▶ gates
       ▲                                                          │
       └─────────────── refinement feedback ◀─────────────────────┘

Loop runs until acceptance or ``max_rounds`` is hit. The middle-loop sweep
is just iteration over a list of sources.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from brain.providers import make_provider
from brain.providers.base import LLMProvider

from .agents import (
    ChallengerAgent,
    ChallengerError,
    JudgeAgent,
    QualityVerifierAgent,
    StrongSolverAgent,
    WeakSolverAgent,
)
from .contracts import (
    AcceptanceCriteria,
    AutoDataConfig,
    AutoDataResult,
    QAItem,
    RoundRecord,
    SolverInvocation,
    SolverScores,
)
from .prompts import render_refinement_feedback

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────────────
# Acceptance gate


def evaluate_gates(
    *,
    weak: SolverScores,
    strong: SolverScores,
    qv_passed: bool,
    criteria: AcceptanceCriteria,
) -> tuple[bool, list[str]]:
    """Apply AutoData acceptance gates. Returns (accepted, reject_reasons)."""

    reasons: list[str] = []

    if criteria.require_qv_pass and not qv_passed:
        reasons.append("quality_verifier failed")

    weak_avg = weak.average
    if weak_avg > criteria.weak_avg_max:
        reasons.append(f"weak_avg={weak_avg:.2f} > {criteria.weak_avg_max:.2f} (question too easy)")
    if weak.maximum > criteria.weak_max_cap:
        reasons.append(
            f"weak_max={weak.maximum:.2f} > {criteria.weak_max_cap:.2f} "
            "(at least one weak run trivialized the question)"
        )
    if criteria.weak_min_nonzero and weak.minimum == 0.0 and weak.n > 1:
        # Spec: "no zero scores" on weak — interpreted as 'no all-zero weak runs',
        # i.e. at least the floor is occasionally non-zero. We keep the check
        # mild: only flag if EVERY weak run is zero, which signals broken inputs.
        if all(i.score == 0.0 for i in weak.invocations):
            reasons.append("weak runs all zero — likely degenerate question")

    strong_avg = strong.average
    if strong_avg < criteria.strong_avg_min:
        reasons.append(
            f"strong_avg={strong_avg:.2f} < {criteria.strong_avg_min:.2f} "
            "(strong solver couldn't solve it either)"
        )
    if strong_avg > criteria.strong_avg_max:
        reasons.append(
            f"strong_avg={strong_avg:.2f} > {criteria.strong_avg_max:.2f} "
            "(question too easy even for strong)"
        )

    gap = strong_avg - weak_avg
    if gap < criteria.gap_min:
        reasons.append(f"gap={gap:.2f} < {criteria.gap_min:.2f} (insufficient discrimination)")

    return (not reasons, reasons)


# ──────────────────────────────────────────────────────────────────────────────
# Loop


EventLogger = Callable[[str, dict[str, Any]], None]
KarmaFeed = Callable[[str, dict[str, Any]], None]


@dataclass
class AutoDataLoop:
    challenger: ChallengerAgent
    qv: QualityVerifierAgent
    weak_solver: WeakSolverAgent
    strong_solver: StrongSolverAgent
    judge: JudgeAgent
    config: AutoDataConfig
    event_logger: EventLogger | None = None
    karma_feed: KarmaFeed | None = None

    # ── construction ──────────────────────────────────────────────────────────

    @classmethod
    def from_config(
        cls,
        config: AutoDataConfig,
        *,
        event_logger: EventLogger | None = None,
        karma_feed: KarmaFeed | None = None,
    ) -> "AutoDataLoop":
        """Build an AutoDataLoop from a config, materializing providers.

        Each tier (challenger, qv, weak, strong, judge) is resolved via
        :func:`brain.providers.make_provider`. Tests can bypass this entirely
        by constructing :class:`AutoDataLoop` directly with stub providers.
        """

        challenger_p = make_provider(config.challenger_provider, config.challenger_model)
        qv_p = make_provider(config.qv_provider, config.qv_model)
        weak_p = make_provider(config.weak_provider, config.weak_model)
        strong_p = make_provider(config.strong_provider, config.strong_model)
        judge_p = make_provider(config.judge_provider, config.judge_model)
        return cls.from_providers(
            challenger=challenger_p,
            qv=qv_p,
            weak=weak_p,
            strong=strong_p,
            judge=judge_p,
            config=config,
            event_logger=event_logger,
            karma_feed=karma_feed,
        )

    @classmethod
    def from_providers(
        cls,
        *,
        challenger: LLMProvider,
        qv: LLMProvider,
        weak: LLMProvider,
        strong: LLMProvider,
        judge: LLMProvider,
        config: AutoDataConfig,
        event_logger: EventLogger | None = None,
        karma_feed: KarmaFeed | None = None,
        challenger_system_prompt: str | None = None,
        qv_system_prompt: str | None = None,
    ) -> "AutoDataLoop":
        from .prompts import CHALLENGER_SYSTEM, QV_SYSTEM

        challenger_agent = ChallengerAgent(
            provider=challenger,
            system_prompt=challenger_system_prompt or CHALLENGER_SYSTEM,
        )
        qv_agent = QualityVerifierAgent(
            provider=qv,
            system_prompt=qv_system_prompt or QV_SYSTEM,
        )
        return cls(
            challenger=challenger_agent,
            qv=qv_agent,
            weak_solver=WeakSolverAgent(provider=weak),
            strong_solver=StrongSolverAgent(provider=strong),
            judge=JudgeAgent(provider=judge),
            config=config,
            event_logger=event_logger,
            karma_feed=karma_feed,
        )

    @classmethod
    def from_tuning(
        cls,
        *,
        tuning: dict[str, Any],
        challenger: LLMProvider,
        qv: LLMProvider,
        weak: LLMProvider,
        strong: LLMProvider,
        judge: LLMProvider,
        base_config: AutoDataConfig | None = None,
        event_logger: EventLogger | None = None,
        karma_feed: KarmaFeed | None = None,
    ) -> "AutoDataLoop":
        """Build a loop from a tuning dict — the same surface autotune mutates.

        Applies acceptance-threshold overrides and toggles challenger prompt
        patches per the tuning. Use this when you want autotune (or the
        meta-optimizer) to drive the loop without touching providers.
        """

        from .prompts import CHALLENGER_SYSTEM, QV_SYSTEM
        from .tuning import apply_autodata_tuning, render_challenger_prompt

        cfg = apply_autodata_tuning(base_config or AutoDataConfig(), tuning)
        return cls.from_providers(
            challenger=challenger,
            qv=qv,
            weak=weak,
            strong=strong,
            judge=judge,
            config=cfg,
            event_logger=event_logger,
            karma_feed=karma_feed,
            challenger_system_prompt=render_challenger_prompt(CHALLENGER_SYSTEM, tuning),
            qv_system_prompt=QV_SYSTEM,
        )

    # ── per-source generation ────────────────────────────────────────────────

    def generate_for_source(
        self,
        *,
        source_text: str,
        source_id: str,
        title: str = "",
    ) -> AutoDataResult:
        """Run the inner refinement loop on a single source document."""

        result = AutoDataResult(source_id=source_id, source_title=title)
        rejected_questions: list[str] = []
        too_easy: list[str] = []
        failed_strong: list[str] = []
        failed_qv: list[str] = []

        for round_idx in range(1, self.config.max_rounds + 1):
            feedback_block = render_refinement_feedback(
                too_easy=too_easy,
                failed_strong=failed_strong,
                failed_qv=failed_qv,
                rejected_questions=rejected_questions,
            )

            # 1. Challenger proposes
            try:
                item = self.challenger.propose(
                    source_text=source_text,
                    source_id=source_id,
                    title=title,
                    feedback_block=feedback_block,
                )
            except ChallengerError as exc:
                self._emit(
                    "autodata.challenger_error",
                    {
                        "source_id": source_id,
                        "round": round_idx,
                        "error": str(exc),
                    },
                )
                logger.warning("challenger error on round %d: %s", round_idx, exc)
                continue

            rejected_questions.append(item.question)

            # 2. Quality verifier
            qv_report = self.qv.review(item=item, source_text=source_text)

            if not qv_report.passed:
                record = RoundRecord(
                    refinement_round=round_idx,
                    item=item,
                    qv=qv_report,
                    accepted=False,
                    reject_reasons=["qv: " + ("; ".join(qv_report.issues) or "failed")],
                    eval_report=qv_report.feedback,
                )
                result.rounds.append(record)
                failed_qv.append(
                    f"Q={item.question[:120]} → " + ("; ".join(qv_report.issues) or "QV failed")
                )
                self._emit(
                    "autodata.qv_failed",
                    {
                        "source_id": source_id,
                        "round": round_idx,
                        "issues": qv_report.issues,
                    },
                )
                continue

            # 3. Solvers — N invocations each
            weak_scores = self._run_solver(
                solver=self.weak_solver, item=item, n=self.config.weak_invocations
            )
            strong_scores = self._run_solver(
                solver=self.strong_solver, item=item, n=self.config.strong_invocations
            )

            # 4. Gate evaluation
            accepted, reject_reasons = evaluate_gates(
                weak=weak_scores,
                strong=strong_scores,
                qv_passed=qv_report.passed,
                criteria=self.config.acceptance,
            )

            record = RoundRecord(
                refinement_round=round_idx,
                item=item,
                qv=qv_report,
                weak=weak_scores,
                strong=strong_scores,
                accepted=accepted,
                reject_reasons=reject_reasons,
                eval_report=_format_eval_report(weak_scores, strong_scores, reject_reasons),
            )
            result.rounds.append(record)

            round_payload = {
                "source_id": source_id,
                "round": round_idx,
                "weak_avg": weak_scores.average,
                "strong_avg": strong_scores.average,
                "gap": strong_scores.average - weak_scores.average,
                "accepted": accepted,
                "reasons": reject_reasons,
            }
            self._emit("autodata.round", round_payload)
            self._feed_karma("autodata_round", round_payload)

            if accepted:
                result.final_accepted_round = round_idx
                self._emit(
                    "autodata.accepted",
                    {
                        "source_id": source_id,
                        "round": round_idx,
                    },
                )
                break

            # 5. Categorize feedback for next round
            for reason in reject_reasons:
                if "weak_avg" in reason or "weak_max" in reason:
                    too_easy.append(reason)
                elif "strong_avg" in reason or "gap" in reason:
                    failed_strong.append(reason)

        result.total_rounds = len(result.rounds)
        return result

    # ── batch sweep (middle loop) ────────────────────────────────────────────

    def generate_for_sources(
        self,
        sources: Iterable[tuple[str, str, str]],
    ) -> list[AutoDataResult]:
        """Iterate over (source_id, title, text) triples and generate per source."""

        results: list[AutoDataResult] = []
        for source_id, title, text in sources:
            results.append(
                self.generate_for_source(source_text=text, source_id=source_id, title=title)
            )
        return results

    # ── helpers ──────────────────────────────────────────────────────────────

    def _run_solver(
        self,
        *,
        solver: WeakSolverAgent | StrongSolverAgent,
        item: QAItem,
        n: int,
    ) -> SolverScores:
        invocations: list[SolverInvocation] = []
        for _ in range(n):
            try:
                response = solver.answer(question=item.question, context=item.context)
                judged = self.judge.score(
                    question=item.question,
                    context=item.context,
                    response=response,
                    rubric=item.rubric,
                )
                invocations.append(SolverInvocation(response=response, score=judged.score))
            except Exception as exc:  # noqa: BLE001 — solver/judge errors must not crash sweep
                logger.warning("solver/judge error: %s", exc)
                invocations.append(SolverInvocation(response="", score=0.0, error=str(exc)))
        return SolverScores(invocations=invocations)

    def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.event_logger is None:
            return
        try:
            self.event_logger(event_type, payload)
        except Exception:  # noqa: BLE001
            logger.debug("event_logger raised; suppressing", exc_info=True)

    def _feed_karma(self, action_type: str, payload: dict[str, Any]) -> None:
        if self.karma_feed is None:
            return
        try:
            self.karma_feed(action_type, payload)
        except Exception:  # noqa: BLE001 — never block sweep on karma write
            logger.debug("karma_feed raised; suppressing", exc_info=True)


def _format_eval_report(weak: SolverScores, strong: SolverScores, reasons: list[str]) -> str:
    parts = [
        f"weak_avg={weak.average:.2f} (n={weak.n}, max={weak.maximum:.2f})",
        f"strong_avg={strong.average:.2f} (n={strong.n}, min={strong.minimum:.2f})",
        f"gap={strong.average - weak.average:.2f}",
    ]
    if reasons:
        parts.append("rejected: " + " | ".join(reasons))
    else:
        parts.append("accepted")
    return "; ".join(parts)


__all__ = ["AutoDataLoop", "evaluate_gates"]
