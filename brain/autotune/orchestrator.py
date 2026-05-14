"""Top-level self-improvement cycle for autotune and Antahkarana.

Coordinates diagnosis, replay-derived idea seeding, Sankalpa goals,
meta-learning, targeted autotune runs, and aggregate cycle outcome recording.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain.autotune.cycle_outcomes import record_cycle_outcome
from brain.autotune.cycle_lineage import persist_cycle_lineage
from brain.autotune.environment_bridge import EnvironmentReplayBridge
from brain.autotune.meta import MetaLearner
from brain.autotune.property_contracts import unsupported_properties
from brain.autotune.replay_bridge import ReplayBridge
from brain.autotune.scientific_experiments import persist_scientific_experiments
from brain.autotune.self_improve import ImprovementTarget, SelfImprovementPlanner
from brain.state.db import get_connection

log = logging.getLogger(__name__)

_LLM_IDEA_PROMPT_ID = "antahkarana.autotune.idea_generation"
_PROMPT_TEXT_BUDGET = 4000
_LLM_IDEA_SIGNALS = {
    "autotune_failures",
    "benchmark_pressure",
    "karma_regret",
    "sankalpa_gap",
    "cycle_stall",
}


@dataclass
class CycleResult:
    cycle_id: str
    started_at: datetime
    finished_at: datetime | None = None
    targets_found: int = 0
    ideas_seeded: int = 0
    benchmark_candidates_seeded: int = 0
    benchmark_candidate_ids: list[str] = field(default_factory=list)
    experiment_ids: list[str] = field(default_factory=list)
    goals_registered: list[str] = field(default_factory=list)
    meta_memories_written: int = 0
    runs_executed: list[dict[str, Any]] = field(default_factory=list)
    goals_advanced: int = 0
    cognitive_outcome: dict[str, Any] = field(default_factory=dict)
    dry_run: bool = False
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "cycle_id": self.cycle_id,
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "targets_found": self.targets_found,
            "ideas_seeded": self.ideas_seeded,
            "benchmark_candidates_seeded": self.benchmark_candidates_seeded,
            "benchmark_candidate_ids": self.benchmark_candidate_ids,
            "experiment_ids": self.experiment_ids,
            "goals_registered": self.goals_registered,
            "meta_memories_written": self.meta_memories_written,
            "runs_executed": self.runs_executed,
            "goals_advanced": self.goals_advanced,
            "cognitive_outcome": self.cognitive_outcome,
            "dry_run": self.dry_run,
            "errors": self.errors,
        }


@dataclass(frozen=True)
class TargetExecutionPlan:
    """Concrete evidence-bound execution plan for one improvement target."""

    target_key: str
    lane: str
    signal_type: str
    required_pack: str
    confirmation_pack: str | None = None
    source_candidate_ids: list[str] = field(default_factory=list)
    source_replay_case_ids: list[str] = field(default_factory=list)
    source_episode_ids: list[str] = field(default_factory=list)
    unsupported_candidate_properties: list[str] = field(default_factory=list)
    force_promoted_candidate_ids: list[str] = field(default_factory=list)
    explicit_candidate_review: bool = False
    max_severity: int = 1
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_key": self.target_key,
            "lane": self.lane,
            "signal_type": self.signal_type,
            "required_pack": self.required_pack,
            "confirmation_pack": self.confirmation_pack,
            "source_candidate_ids": list(self.source_candidate_ids),
            "source_replay_case_ids": list(self.source_replay_case_ids),
            "source_episode_ids": list(self.source_episode_ids),
            "unsupported_candidate_properties": list(self.unsupported_candidate_properties),
            "force_promoted_candidate_ids": list(self.force_promoted_candidate_ids),
            "explicit_candidate_review": self.explicit_candidate_review,
            "max_severity": self.max_severity,
            "reasons": list(self.reasons),
        }


class SelfImprovementOrchestrator:
    """Coordinate the full self-improvement loop for SecondBrain."""

    def __init__(
        self,
        *,
        runner: Any,  # brain.autotune.runner.AutotuneRunner
        antahkarana_db: Path | str | None = None,
        grounded_db: Path | str | None = None,
        environment_db: Path | str | None = None,
        low_score_threshold: float = 0.5,
        min_regret_count: int = 2,
    ) -> None:
        self._runner = runner
        self._antahkarana_db = Path(antahkarana_db) if antahkarana_db else None
        self._grounded_db = Path(grounded_db) if grounded_db else None
        self._environment_db = Path(environment_db) if environment_db else None
        self._planner = SelfImprovementPlanner(
            antahkarana_db=antahkarana_db,
            autotune_store=runner.store,
            grounded_db=grounded_db,
            environment_db=environment_db,
            low_score_threshold=low_score_threshold,
            min_regret_count=min_regret_count,
        )
        self._meta = MetaLearner(runner.store)

    def diagnose(self) -> list[ImprovementTarget]:
        """Scan all signal sources and return ranked improvement targets."""
        targets = self._planner.scan()
        log.info("orchestrator: found %d improvement targets", len(targets))
        return targets

    def explain_plan(
        self,
        *,
        max_lanes: int = 1,
        pack: str = "smoke",
        pin_lane: str | None = None,
    ) -> dict[str, Any]:
        """Return the evidence-bound execution plan without mutating state."""
        targets = self.diagnose()
        if pin_lane:
            targets = [target for target in targets if target.lane == pin_lane]
        selected: list[dict[str, Any]] = []
        seen_lanes: set[str] = set()
        errors: list[str] = []
        for target in targets:
            if len(seen_lanes) >= max_lanes:
                break
            if target.lane in seen_lanes:
                continue
            try:
                self._runner.registry.get(target.lane)
            except KeyError:
                errors.append(f"lane '{target.lane}' not in registry")
                continue
            seen_lanes.add(target.lane)
            plan = build_target_execution_plan(
                target,
                requested_pack=pack,
                store=self._runner.store,
            )
            selected.append(
                {
                    "target": _target_payload(target),
                    "target_plan": plan.to_dict(),
                }
            )
        return {
            "requested_pack": pack,
            "pin_lane": pin_lane,
            "max_lanes": max_lanes,
            "targets_found": len(targets),
            "selected": selected,
            "errors": errors,
        }

    def seed_ideas(self, targets: list[ImprovementTarget]) -> int:
        """Inject hypotheses into IdeaMemory for the given improvement targets.

        Two pathways run independently:
          1. ReplayBridge — when a grounded trajectory DB is configured and at
             least one target carries the ``grounded_score`` signal.
          2. EnvironmentReplayBridge — when stored environment episodes show low
             reward or incomplete task groups.
          3. LLM idea generator — for any target whose lane has stalled
             autotune runs, unpurified karma regrets, or unmet sankalpa goals.
             This uses an LLM to propose fresh hypotheses grounded in the
             lane's recent failure types and benchmark candidates, while
             excluding ideas that have already been tried.

        Returns the count of ideas created across both pathways.
        """
        created = 0
        if self._grounded_db and self._grounded_db.exists():
            relevant_lanes = {t.lane for t in targets if t.signal_type == "grounded_score"}
            if relevant_lanes:
                try:
                    bridge = ReplayBridge(self._grounded_db)
                    created += len(bridge.seed_ideas(self._runner.idea_memory))
                except Exception as exc:
                    log.warning("orchestrator: replay bridge failed: %s", exc)

        if self._environment_db and self._environment_db.exists():
            relevant_lanes = {t.lane for t in targets if t.signal_type == "environment_score"}
            if relevant_lanes:
                try:
                    bridge = EnvironmentReplayBridge(self._environment_db)
                    created += len(bridge.seed_ideas(self._runner.idea_memory))
                except Exception as exc:
                    log.warning("orchestrator: environment replay bridge failed: %s", exc)

        llm_lanes = {t.lane for t in targets if t.signal_type in _LLM_IDEA_SIGNALS}
        for lane in llm_lanes:
            lane_targets = [t for t in targets if t.lane == lane]
            try:
                created += self._seed_llm_ideas_for_lane(lane=lane, targets=lane_targets)
            except Exception as exc:
                log.warning("orchestrator: llm idea seeding failed for lane=%s: %s", lane, exc)

        log.info("orchestrator: seeded %d ideas total", created)
        return created

    def seed_benchmark_candidates(self, targets: list[ImprovementTarget]) -> list[str]:
        """Inject replayable real-failure cases into benchmark candidate queues."""
        if not self._environment_db or not self._environment_db.exists():
            return []
        relevant_lanes = {t.lane for t in targets if t.signal_type == "environment_score"}
        if not relevant_lanes:
            return []
        try:
            bridge = EnvironmentReplayBridge(self._environment_db)
            created = bridge.seed_benchmark_candidates(self._runner.store)
        except Exception as exc:
            log.warning("orchestrator: environment benchmark bridge failed: %s", exc)
            return []
        candidate_ids = [str(item.candidate_id) for item in created if item.candidate_id]
        log.info("orchestrator: seeded %d benchmark candidate(s)", len(candidate_ids))
        return candidate_ids

    def _seed_llm_ideas_for_lane(self, *, lane: str, targets: list[ImprovementTarget]) -> int:
        """Ask an LLM for fresh ideas for ``lane``; persist new ones to IdeaMemory.

        Returns the count of new ideas inserted (skips duplicates of existing
        proposed/tried/reverted titles to prevent recycling).
        """
        runner = self._runner
        provider = None
        if hasattr(runner, "_resolve_llm_provider"):
            try:
                provider = runner._resolve_llm_provider()
            except Exception:
                provider = None
        if provider is None:
            return 0

        store = runner.store
        spec = self._lane_spec(lane)
        if spec is None:
            return 0

        prior_ideas = store.list_ideas(lane=lane, limit=30)
        prior_payload = [
            {"title": idea.title, "status": idea.status, "tags": list(idea.tags)}
            for idea in prior_ideas
        ]
        existing_titles = {self._normalize_title(idea.title) for idea in prior_ideas}

        candidates = store.list_benchmark_candidates(
            lane=lane,
            statuses=["pending_triage", "needs_enrichment", "triaged", "promoted", "proposed"],
            limit=8,
        )
        candidate_payload = [
            {
                "candidate_id": c.candidate_id,
                "query": c.query,
                "failure_type": c.failure_type,
                "severity": c.severity,
                "expected_properties": list(c.expected_properties),
                "expected_tools": list(c.expected_tools),
                "forbidden_tools": list(c.forbidden_tools),
            }
            for c in candidates
        ]
        pressure = store.benchmark_pressure(lane)
        failure_counts = (
            pressure.get("failure_type_counts", {}) if isinstance(pressure, dict) else {}
        )
        signal_summary = self._summarize_targets(targets)
        prompt_text = self._read_mutable_prompt(spec)

        from brain.antahkarana.prompting import complete_json_prompt

        invocation = complete_json_prompt(
            _LLM_IDEA_PROMPT_ID,
            variables={
                "lane": lane,
                "signal_summary": signal_summary,
                "failure_type_counts_json": json.dumps(failure_counts, default=str),
                "recent_candidates_json": json.dumps(candidate_payload, default=str),
                "prior_ideas_json": json.dumps(prior_payload, default=str),
                "prompt_text": prompt_text[:_PROMPT_TEXT_BUDGET],
                "max_ideas": "4",
            },
            ctx={"llm_provider": provider},
        )
        response = invocation.response or {}
        ideas = response.get("ideas") if isinstance(response, dict) else None
        if not isinstance(ideas, list):
            return 0

        target_files = list(spec.mutable_paths)
        mutation_strategy = "prompt_section_edit" if spec.kind == "prompt" else "config_patch"
        added = 0
        for raw in ideas:
            if not isinstance(raw, dict):
                continue
            title = str(raw.get("title") or "").strip()
            hypothesis = str(raw.get("hypothesis") or "").strip()
            if not title or not hypothesis:
                continue
            if self._normalize_title(title) in existing_titles:
                continue
            tags = [str(tag).strip() for tag in raw.get("tags", []) if str(tag).strip()]
            try:
                priority = float(raw.get("priority", 1.0))
            except (TypeError, ValueError):
                priority = 1.0
            priority = max(0.0, min(1.5, priority))
            try:
                runner.idea_memory.add(
                    lane=lane,
                    source="model",
                    title=title[:160],
                    hypothesis=hypothesis,
                    expected_effect=str(raw.get("expected_effect") or "") or None,
                    mutation_strategy=mutation_strategy,
                    target_files=target_files,
                    tags=tags or ["llm-generated"],
                    priority=priority,
                )
                existing_titles.add(self._normalize_title(title))
                added += 1
            except Exception as exc:
                log.warning("orchestrator: failed to persist llm idea for lane=%s: %s", lane, exc)
        log.info("orchestrator: llm seeded %d ideas for lane=%s", added, lane)
        return added

    def _lane_spec(self, lane: str) -> Any:
        try:
            return self._runner.registry.get(lane)
        except Exception:
            return None

    def _read_mutable_prompt(self, spec: Any) -> str:
        try:
            paths = list(spec.mutable_paths)
        except Exception:
            return ""
        if not paths:
            return ""
        candidate = Path(self._runner.repo_root) / paths[0]
        try:
            return candidate.read_text(encoding="utf-8")
        except Exception:
            return ""

    @staticmethod
    def _summarize_targets(targets: list[ImprovementTarget]) -> str:
        if not targets:
            return ""
        lines = []
        for t in targets[:6]:
            lines.append(
                f"- signal={t.signal_type} domain={t.domain} priority={t.priority:.2f} :: {t.rationale}"  # noqa: E501
            )
        return "\n".join(lines)

    @staticmethod
    def _normalize_title(title: str) -> str:
        return " ".join(title.lower().split())

    def register_goals(self, targets: list[ImprovementTarget], top_n: int = 3) -> list[str]:
        """Create Sankalpa goals for the top-N improvement targets.

        Returns the list of goal IDs registered.
        """
        if not self._antahkarana_db:
            return []

        from brain.antahkarana.db import get_connection
        from brain.antahkarana.sankalpa.models import Goal

        goal_ids: list[str] = []
        for target in targets[:top_n]:
            goal_id = f"autoimprove-{target.lane}-{uuid.uuid4().hex[:8]}"
            goal = Goal(
                id=goal_id,
                title=f"[autotune] Improve {target.lane}: {target.domain}",
                status="active",
                priority=target.priority,
                success_criteria=[
                    f"Signal type '{target.signal_type}' drops below critical threshold",
                    f"At least one autotune run promoted for lane '{target.lane}'",
                ],
                related_projects=["autotune", target.lane],
            )
            try:
                with get_connection(str(self._antahkarana_db)) as conn:
                    conn.execute(
                        """INSERT OR IGNORE INTO sankalpa_goals
                           (id, title, parent_id, status, priority, deadline,
                            success_criteria_json, progress, related_projects_json,
                            created_at, updated_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            goal.id,
                            goal.title,
                            goal.parent_id,
                            goal.status,
                            goal.priority,
                            goal.deadline,
                            __import__("json").dumps(goal.success_criteria),
                            goal.progress,
                            __import__("json").dumps(goal.related_projects),
                            goal.created_at.isoformat(),
                            goal.updated_at.isoformat(),
                        ),
                    )
                    conn.commit()
                goal_ids.append(goal_id)
                log.info(
                    "orchestrator: registered sankalpa goal %s for lane=%s", goal_id, target.lane
                )
            except Exception as exc:
                log.warning("orchestrator: failed to register goal for %s: %s", target.lane, exc)
        return goal_ids

    def advance_meta_learning(self) -> dict[str, Any]:
        """Extract strategy priors from run history, store in Chitta.

        Returns the winning patterns dict for reporting.
        """
        patterns = self._meta.winning_patterns()
        written = 0
        try:
            written = self._meta.store_as_chitta_memory(self._runner.antahkarana)
        except Exception as exc:
            log.warning("orchestrator: chitta memory write failed: %s", exc)
        log.info("orchestrator: meta-learning wrote %d chitta memories", written)
        return {"patterns": patterns, "chitta_memories_written": written}

    def _execute_for_target(
        self,
        target: ImprovementTarget,
        *,
        plan: TargetExecutionPlan,
        pack: str = "smoke",
        dry_run: bool = False,
        ignore_pause: bool = False,
    ) -> dict[str, Any]:
        """Run autotune for one ImprovementTarget, optionally injecting best idea."""
        # Choose the best strategy from meta-learning
        best_strategy = self._meta.best_strategy_for(target.lane)

        # Find the top seeded idea for this lane
        idea_record = self._runner.idea_memory.next_for_lane(target.lane)
        idea_hint: str | None = None
        if idea_record:
            idea_hint = idea_record.hypothesis[:120]

        log.info(
            "orchestrator: executing autotune run lane=%s strategy=%s dry_run=%s",
            target.lane,
            best_strategy,
            dry_run,
        )

        if dry_run:
            return {
                "lane": target.lane,
                "dry_run": True,
                "best_strategy": best_strategy,
                "idea_hint": idea_hint,
                "signal_type": target.signal_type,
                "target_domain": target.domain,
                "target_key": _target_key(target),
                "target_plan": plan.to_dict(),
            }

        try:
            replay_obligations = self._run_source_replays(plan)
            unresolved_failed_replay_suites = self._unresolved_failed_replay_suites(plan)
            run_context = {
                "target_execution_plan": plan.to_dict(),
                "covered_candidate_ids": list(plan.source_candidate_ids),
                "unsupported_candidate_properties": list(plan.unsupported_candidate_properties),
                "force_promoted_candidate_ids": list(plan.force_promoted_candidate_ids),
                "explicit_candidate_review": plan.explicit_candidate_review,
                "unresolved_failed_replay_suites": unresolved_failed_replay_suites,
                "replayed_case_ids": replay_obligations["replayed_case_ids"],
                "passed_replay_case_ids": replay_obligations["passed_replay_case_ids"],
                "failed_replay_case_ids": replay_obligations["failed_replay_case_ids"],
                "replay_results": replay_obligations["replay_results"],
            }
            result = self._runner.run(
                lane=target.lane,
                pack=plan.required_pack,
                idea=idea_hint,
                dry_run=False,
                ignore_pause=ignore_pause,
                run_context=run_context,
            )
            runs = list(result.runs) if hasattr(result, "runs") else []
            promoted = sum(1 for item in runs if _run_cleared_promotion_gate(item))
            reverted = sum(1 for item in runs if getattr(item, "status", None) == "reverted")
            failed = sum(
                1 for item in runs if getattr(item, "status", None) in {"failed", "timeout"}
            )
            if promoted:
                status = "improved"
            elif runs:
                status = "no_change"
            else:
                status = "no_runs"
            run_evidence = [_run_evidence(item) for item in runs]
            scientific_evidence = []
            for item in runs:
                evidence = _scientific_evidence(item)
                if evidence:
                    scientific_evidence.append(evidence)
            promotion_gates = [
                evidence["promotion_gate"]
                for evidence in run_evidence
                if isinstance(evidence.get("promotion_gate"), dict)
            ]
            run_summary = {
                "lane": target.lane,
                "status": status,
                "runs": len(runs),
                "promoted": promoted,
                "reverted": reverted,
                "failed": failed,
                "best_strategy": best_strategy,
                "idea_hint": idea_hint,
                "signal_type": target.signal_type,
                "target_domain": target.domain,
                "target_key": _target_key(target),
                "target_plan": plan.to_dict(),
                "replay_obligations": replay_obligations,
                "scientific_evidence": scientific_evidence,
                "run_evidence": run_evidence,
                "promotion_gates": promotion_gates,
            }
            self._update_source_closure(plan=plan, run_summary=run_summary)
        except Exception as exc:
            log.error("orchestrator: autotune run failed for lane=%s: %s", target.lane, exc)
            run_summary = {
                "lane": target.lane,
                "status": "error",
                "error": str(exc),
                "signal_type": target.signal_type,
                "target_domain": target.domain,
                "target_key": _target_key(target),
                "target_plan": plan.to_dict(),
            }
            self._update_source_closure(plan=plan, run_summary=run_summary)

        return run_summary

    def _run_source_replays(self, plan: TargetExecutionPlan) -> dict[str, Any]:
        """Execute replay obligations before attempting a target mutation."""
        replay_ids = list(dict.fromkeys(plan.source_replay_case_ids))
        payload: dict[str, Any] = {
            "required_replay_case_ids": replay_ids,
            "replayed_case_ids": [],
            "passed_replay_case_ids": [],
            "failed_replay_case_ids": [],
            "replay_results": [],
        }
        if not replay_ids:
            return payload
        try:
            from brain.config import get_settings
            from brain.obs import DecisionTraceStore
            from brain.quality.service import QualityService
            from brain.state import EventLog

            settings = get_settings()
            service = QualityService.from_settings(
                settings=settings,
                event_log=EventLog(settings.paths.db_path),
                trace_store=DecisionTraceStore(settings.paths.db_path),
            )
        except Exception as exc:  # noqa: BLE001 - replay failure should become gate evidence
            payload["replay_results"].append(
                {
                    "status": "not_runnable",
                    "error": str(exc),
                    "case_ids": replay_ids,
                }
            )
            return payload

        for case_id in replay_ids:
            try:
                result = service.run_replay_case(case_id)
            except Exception as exc:  # noqa: BLE001
                result = {
                    "status": "failed",
                    "error": str(exc),
                    "result": {"case_id": case_id, "status": "failed", "passed": False},
                }
            payload["replayed_case_ids"].append(case_id)
            payload["replay_results"].append(result)
            status = str((result or {}).get("status") or "")
            if status == "passed":
                payload["passed_replay_case_ids"].append(case_id)
            else:
                payload["failed_replay_case_ids"].append(case_id)
        return payload

    def _unresolved_failed_replay_suites(self, plan: TargetExecutionPlan) -> list[str]:
        """Return failed replay suites that still touch this lane."""
        db_path = getattr(self._runner.store, "db_path", None)
        if not isinstance(db_path, str | Path):
            return []
        clauses = ["status IN ('failed', 'not_runnable')"]
        params: list[Any] = []
        if plan.lane:
            clauses.append("(lane = ? OR target_suite = ?)")
            params.extend([plan.lane, f"internal_replay:{plan.lane}"])
        where = " AND ".join(clauses)
        try:
            with get_connection(db_path) as conn:
                rows = conn.execute(
                    f"""
                    SELECT DISTINCT target_suite
                    FROM quality_replay_cases
                    WHERE {where}
                    ORDER BY target_suite ASC
                    LIMIT 20
                    """,
                    tuple(params),
                ).fetchall()
        except Exception:
            return []
        return [str(row[0] or "").strip() for row in rows if str(row[0] or "").strip()]

    def _update_source_closure(
        self,
        *,
        plan: TargetExecutionPlan,
        run_summary: dict[str, Any],
    ) -> None:
        """Mark source benchmark pressure fixed or still failing after a cycle attempt."""
        if not plan.source_candidate_ids:
            return
        status = "fixed" if int(run_summary.get("promoted") or 0) > 0 else "still_failing"
        run_id = _first_promoted_run_id(run_summary) if status == "fixed" else None
        evidence = {
            "cycle_target_key": plan.target_key,
            "target_plan": plan.to_dict(),
            "run_summary": {
                "lane": run_summary.get("lane"),
                "status": run_summary.get("status"),
                "promoted": run_summary.get("promoted"),
                "failed": run_summary.get("failed"),
            },
        }
        update = getattr(self._runner.store, "update_benchmark_candidate_resolution", None)
        if update is None:
            return
        for candidate_id in plan.source_candidate_ids:
            try:
                update(
                    candidate_id,
                    resolution_status=status,
                    resolved_by_run_id=run_id,
                    evidence=evidence,
                )
            except Exception as exc:  # noqa: BLE001 - closure must not hide the run result
                log.warning(
                    "orchestrator: failed to update benchmark closure for %s: %s",
                    candidate_id,
                    exc,
                )

    def _advance_goal_progress(self, run_result: dict[str, Any], goal_id: str) -> bool:
        """Bump goal progress based on whether a run was promoted."""
        if not self._antahkarana_db:
            return False
        promoted = run_result.get("promoted", 0)
        if not promoted:
            return False
        try:
            from brain.antahkarana.db import get_connection

            now = datetime.now(timezone.utc).isoformat()
            with get_connection(str(self._antahkarana_db)) as conn:
                row = conn.execute(
                    "SELECT progress FROM sankalpa_goals WHERE id = ?", (goal_id,)
                ).fetchone()
                if row is None:
                    return False
                current = row["progress"] or 0.0
                new_progress = min(1.0, current + 0.25)  # each promotion = +25%
                conn.execute(
                    "UPDATE sankalpa_goals SET progress = ?, updated_at = ? WHERE id = ?",
                    (new_progress, now, goal_id),
                )
                conn.commit()
            log.info("orchestrator: advanced goal %s progress to %.2f", goal_id, new_progress)
            return True
        except Exception as exc:
            log.warning("orchestrator: failed to advance goal %s: %s", goal_id, exc)
            return False

    def cycle(
        self,
        *,
        dry_run: bool = False,
        max_lanes: int = 1,
        pack: str = "smoke",
        pin_lane: str | None = None,
        ignore_pause: bool = False,
    ) -> CycleResult:
        """Run one full self-improvement cycle.

        Steps:
          1. Diagnose — scan all signal sources.
          2. Seed ideas from grounded replay.
          3. Register Sankalpa goals.
          4. Advance meta-learning (strategy priors → Chitta).
          5. Execute autotune run(s) on top targets.
          6. Advance Sankalpa goal progress for any promotions.

        Args:
            dry_run:   If True, diagnose and seed but do NOT execute runs.
            max_lanes: Maximum number of distinct lanes to run autotune on.
            pack:      Benchmark pack to use for runs.
            pin_lane:  If set, only run this lane regardless of diagnose ranking.
            ignore_pause: If True, operator-requested runs may bypass lane pause state.
        """
        cycle_id = uuid.uuid4().hex[:12]
        result = CycleResult(
            cycle_id=cycle_id,
            started_at=datetime.now(timezone.utc),
            dry_run=dry_run,
        )

        # 1. Diagnose
        targets = self.diagnose()
        result.targets_found = len(targets)

        if pin_lane:
            targets = [t for t in targets if t.lane == pin_lane]

        # 2. Seed ideas
        result.ideas_seeded = self.seed_ideas(targets)
        result.benchmark_candidate_ids = self.seed_benchmark_candidates(targets)
        result.benchmark_candidates_seeded = len(result.benchmark_candidate_ids)

        # 3. Register goals
        result.goals_registered = self.register_goals(targets, top_n=min(max_lanes, 3))

        # 4. Meta-learning
        meta = self.advance_meta_learning()
        result.meta_memories_written = meta.get("chitta_memories_written", 0)

        # 5. Execute runs on top-N distinct lanes
        seen_lanes: set[str] = set()
        selected_targets: list[ImprovementTarget] = []
        goal_index = 0
        for target in targets:
            if len(seen_lanes) >= max_lanes:
                break
            if target.lane in seen_lanes:
                continue
            # Validate lane exists in registry before running
            try:
                self._runner.registry.get(target.lane)
            except KeyError:
                log.debug("orchestrator: lane %r not in registry, skipping", target.lane)
                result.errors.append(f"lane '{target.lane}' not in registry")
                continue
            seen_lanes.add(target.lane)
            selected_targets.append(target)
            target_plan = build_target_execution_plan(
                target,
                requested_pack=pack,
                store=self._runner.store,
            )
            run_summary = self._execute_for_target(
                target,
                plan=target_plan,
                pack=pack,
                dry_run=dry_run,
                ignore_pause=ignore_pause,
            )
            result.runs_executed.append(run_summary)

            # 6. Advance goal progress
            if goal_index < len(result.goals_registered) and not dry_run:
                advanced = self._advance_goal_progress(
                    run_summary, result.goals_registered[goal_index]
                )
                if advanced:
                    result.goals_advanced += 1
            goal_index += 1

        result.finished_at = datetime.now(timezone.utc)
        result.cognitive_outcome = record_cycle_outcome(
            runner=self._runner,
            result=result,
            targets=selected_targets,
            pack=pack,
            pin_lane=pin_lane,
        )
        experiments = persist_scientific_experiments(
            store=self._runner.store,
            result=result,
            targets=selected_targets,
            pack=pack,
            pin_lane=pin_lane,
        )
        result.experiment_ids = [
            str(item.get("experiment_id")) for item in experiments if item.get("experiment_id")
        ]
        persist_cycle_lineage(
            store=self._runner.store,
            result=result,
            targets=targets,
            pack=pack,
            pin_lane=pin_lane,
            max_lanes=max_lanes,
        )
        log.info(
            "orchestrator: cycle %s complete — targets=%d ideas=%d runs=%d memories=%d",
            cycle_id,
            result.targets_found,
            result.ideas_seeded,
            len(result.runs_executed),
            result.meta_memories_written,
        )
        return result


def build_target_execution_plan(
    target: ImprovementTarget,
    *,
    requested_pack: str = "smoke",
    store: Any = None,
) -> TargetExecutionPlan:
    """Derive the pack and source obligations for one improvement target."""
    evidence = dict(target.evidence or {})
    source_candidate_ids = _string_list(
        evidence.get("source_candidate_ids"),
        evidence.get("candidate_ids"),
        evidence.get("candidate_id"),
    )
    source_replay_case_ids = _string_list(
        evidence.get("source_replay_case_ids"),
        evidence.get("replay_case_ids"),
        evidence.get("replay_case_id"),
    )
    source_episode_ids = _string_list(
        evidence.get("source_episode_ids"),
        evidence.get("latest_failed_episode_id"),
        evidence.get("latest_episode_id"),
        evidence.get("source_episode_id"),
        evidence.get("episode_id"),
    )
    max_severity = _int_value(evidence.get("max_severity"), default=1)
    pack_suggestions = _pack_suggestions_from_evidence(evidence)
    unsupported_candidate_properties: list[str] = []
    force_promoted_candidate_ids: list[str] = []
    force_promoted_reviewed: list[bool] = []

    if store is not None and source_candidate_ids:
        for candidate_id in source_candidate_ids:
            try:
                candidate = store.get_benchmark_candidate(candidate_id)
            except Exception:
                candidate = None
            if candidate is None:
                continue
            max_severity = max(max_severity, int(getattr(candidate, "severity", 1) or 1))
            pack_suggestions.extend(
                str(item) for item in getattr(candidate, "pack_suggestions", []) or []
            )
            candidate_lane = str(getattr(candidate, "lane", target.lane) or target.lane)
            candidate_properties = [
                *list(getattr(candidate, "expected_properties", []) or []),
                *list(getattr(candidate, "forbidden_properties", []) or []),
            ]
            unsupported_candidate_properties.extend(
                f"{candidate_id}:{name}"
                for name in unsupported_properties(candidate_lane, candidate_properties)
            )
            source_type = str(getattr(candidate, "source_type", "") or "")
            source_ref = str(getattr(candidate, "source_ref", "") or "").strip()
            metadata = getattr(candidate, "metadata", {}) or {}
            if _is_force_promoted_candidate(candidate):
                force_promoted_candidate_ids.append(str(candidate_id))
                force_promoted_reviewed.append(_candidate_has_explicit_review(candidate))
            if source_type == "quality_replay_case":
                source_replay_case_ids.extend(
                    _string_list(
                        source_ref,
                        metadata.get("replay_case_id") if isinstance(metadata, dict) else None,
                    )
                )
            if source_type == "environment_episode":
                source_episode_ids.extend(
                    _string_list(
                        source_ref,
                        metadata.get("episode_id") if isinstance(metadata, dict) else None,
                    )
                )

    required_pack, reasons = _select_required_pack(
        requested_pack=requested_pack,
        max_severity=max_severity,
        suggestions=pack_suggestions,
    )
    confirmation_pack = _confirmation_pack(
        required_pack=required_pack,
        max_severity=max_severity,
        suggestions=pack_suggestions,
    )
    return TargetExecutionPlan(
        target_key=_target_key(target),
        lane=target.lane,
        signal_type=target.signal_type,
        required_pack=required_pack,
        confirmation_pack=confirmation_pack,
        source_candidate_ids=_unique(source_candidate_ids),
        source_replay_case_ids=_unique(source_replay_case_ids),
        source_episode_ids=_unique(source_episode_ids),
        unsupported_candidate_properties=_unique(unsupported_candidate_properties),
        force_promoted_candidate_ids=_unique(force_promoted_candidate_ids),
        explicit_candidate_review=bool(
            force_promoted_candidate_ids and all(force_promoted_reviewed)
        ),
        max_severity=max_severity,
        reasons=reasons,
    )


def _target_payload(target: ImprovementTarget) -> dict[str, Any]:
    return {
        "lane": target.lane,
        "signal_type": target.signal_type,
        "domain": target.domain,
        "priority": target.priority,
        "rationale": target.rationale,
        "suggested_mutation": target.suggested_mutation,
        "evidence": dict(target.evidence),
        "related_goal_id": target.related_goal_id,
    }


def _pack_suggestions_from_evidence(evidence: dict[str, Any]) -> list[str]:
    raw = evidence.get("pack_suggestions")
    if isinstance(raw, dict):
        return [str(key) for key, value in raw.items() if int(value or 0) > 0]
    return _string_list(raw)


def _is_force_promoted_candidate(candidate: Any) -> bool:
    metadata = getattr(candidate, "metadata", {}) or {}
    if not isinstance(metadata, dict):
        metadata = {}
    if bool(
        metadata.get("force_promoted")
        or metadata.get("forced_promotion")
        or metadata.get("force_promote")
    ):
        return True
    decided_by = str(getattr(candidate, "decided_by", "") or "").lower()
    return "force" in decided_by


def _candidate_has_explicit_review(candidate: Any) -> bool:
    metadata = getattr(candidate, "metadata", {}) or {}
    if not isinstance(metadata, dict):
        metadata = {}
    return bool(
        getattr(candidate, "reviewed_by_human", False)
        or metadata.get("explicit_review")
        or metadata.get("reviewed_by_human")
    )


def _select_required_pack(
    *,
    requested_pack: str,
    max_severity: int,
    suggestions: list[str],
) -> tuple[str, list[str]]:
    if requested_pack and requested_pack != "smoke":
        return requested_pack, [f"operator requested pack={requested_pack}"]
    suggestion_set = {item for item in suggestions if item}
    if max_severity >= 4:
        return "hard", [f"high severity source evidence max_severity={max_severity}"]
    if "recent_failures" in suggestion_set:
        return "recent_failures", ["source evidence requested recent_failures"]
    if "regression" in suggestion_set:
        return "regression", ["source evidence requested regression"]
    return requested_pack or "smoke", ["default requested pack"]


def _confirmation_pack(
    *,
    required_pack: str,
    max_severity: int,
    suggestions: list[str],
) -> str | None:
    suggestion_set = {item for item in suggestions if item}
    if max_severity >= 4:
        return "hard"
    if required_pack == "recent_failures" or "regression" in suggestion_set:
        return "regression"
    return None


def _string_list(*values: Any) -> list[str]:
    out: list[str] = []
    for value in values:
        if isinstance(value, list | tuple | set):
            out.extend(str(item).strip() for item in value if str(item).strip())
        else:
            text = str(value or "").strip()
            if text:
                out.append(text)
    return out


def _unique(values: list[str]) -> list[str]:
    return list(dict.fromkeys(value for value in values if value))


def _int_value(value: Any, *, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _first_promoted_run_id(run_summary: dict[str, Any]) -> str | None:
    for evidence in run_summary.get("run_evidence") or []:
        if not isinstance(evidence, dict):
            continue
        gate = evidence.get("promotion_gate")
        if isinstance(gate, dict) and bool(gate.get("allowed")):
            run_id = str(evidence.get("run_id") or "").strip()
            if run_id:
                return run_id
    return None


def _run_cleared_promotion_gate(run: Any) -> bool:
    status = getattr(run, "status", None)
    if status == "promoted":
        return True
    if status != "kept":
        return False
    metadata = getattr(run, "metadata", None)
    gate = metadata.get("promotion_gate") if isinstance(metadata, dict) else None
    if isinstance(gate, dict):
        return bool(gate.get("allowed"))
    return False


def _run_evidence(run: Any) -> dict[str, Any]:
    metadata = getattr(run, "metadata", None)
    gate = metadata.get("promotion_gate") if isinstance(metadata, dict) else None
    confirmation = getattr(run, "confirmation_result", None)
    return {
        "run_id": _safe_value(getattr(run, "run_id", None)),
        "status": _safe_value(getattr(run, "status", None)),
        "primary_metric_value": _safe_float(getattr(run, "primary_metric_value", None)),
        "baseline_primary_value": _safe_float(getattr(run, "baseline_primary_value", None)),
        "raw_primary_gain": _safe_float(getattr(run, "raw_primary_gain", None)),
        "effective_primary_gain": _safe_float(getattr(run, "effective_primary_gain", None)),
        "complexity_penalty": _safe_float(getattr(run, "complexity_penalty", None)),
        "promotion_gate": gate if isinstance(gate, dict) else None,
        "confirmation_status": _safe_value(getattr(confirmation, "status", None)),
        "blocked_stage": _safe_value(getattr(run, "blocked_stage", None)),
        "blocked_reason": _safe_value(getattr(run, "blocked_reason", None)),
        "failure_class": _safe_value(getattr(run, "failure_class", None)),
        "failure_reason": _safe_value(getattr(run, "failure_reason", None)),
        "candidate_commit": _safe_value(getattr(run, "candidate_commit", None)),
        "files_touched": list(getattr(run, "files_touched", []) or []),
        "diff_summary": list(getattr(run, "diff_summary", []) or []),
        "lines_added": _safe_value(getattr(run, "lines_added", None)),
        "lines_removed": _safe_value(getattr(run, "lines_removed", None)),
        "model": _safe_value(getattr(run, "model", None)),
        "token_usage": _safe_value(getattr(run, "token_usage", None)),
        "pack": _safe_value(getattr(run, "pack", None)),
        "mutation_strategy": _safe_value(metadata.get("mutation_strategy"))
        if isinstance(metadata, dict)
        else None,
    }


def _scientific_evidence(run: Any) -> dict[str, Any]:
    metadata = getattr(run, "metadata", None)
    evidence = metadata.get("scientific_evidence") if isinstance(metadata, dict) else None
    if not isinstance(evidence, dict):
        return {}
    payload = dict(evidence)
    run_id = _safe_value(getattr(run, "run_id", None))
    if run_id is not None:
        payload.setdefault("run_id", run_id)
    status = _safe_value(getattr(run, "status", None))
    if status is not None:
        payload.setdefault("status", status)
    gate = metadata.get("promotion_gate") if isinstance(metadata, dict) else None
    if isinstance(gate, dict):
        payload.setdefault("promotion_gate_allowed", bool(gate.get("allowed")))
    return payload


def _target_key(target: ImprovementTarget) -> str:
    return "|".join([target.lane, target.signal_type, target.domain])


def _safe_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if not isinstance(value, int | float):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _safe_value(value: Any) -> Any:
    if isinstance(value, str | int | float | bool) or value is None:
        return value
    return None
