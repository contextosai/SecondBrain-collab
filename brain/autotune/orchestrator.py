"""Self-Improvement Orchestrator — the top-level self-improvement cycle.

Ties together:
  - SelfImprovementPlanner  (diagnose signal sources → ImprovementTargets)
  - MetaLearner             (extract strategy priors, store in Chitta)
  - ReplayBridge            (seed ideas from grounded trajectory gaps)
  - AutotuneRunner          (execute targeted improvement runs)
  - Antahkarana Sankalpa    (register and advance improvement goals)

Usage (programmatic)::

    orchestrator = SelfImprovementOrchestrator(
        runner=runner,
        antahkarana_db=antahkarana_db_path,
        grounded_db=grounded_db_path,
    )
    result = orchestrator.cycle()

Usage (CLI)::

    sb autotune improve [--lane NAME] [--dry-run] [--max-lanes N]
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain.autotune.meta import MetaLearner
from brain.autotune.replay_bridge import ReplayBridge
from brain.autotune.self_improve import ImprovementTarget, SelfImprovementPlanner

log = logging.getLogger(__name__)

_LLM_IDEA_PROMPT_ID = "antahkarana.autotune.idea_generation"
_PROMPT_TEXT_BUDGET = 4000


# ---------------------------------------------------------------------------
# Cycle result model
# ---------------------------------------------------------------------------


@dataclass
class CycleResult:
    cycle_id: str
    started_at: datetime
    finished_at: datetime | None = None
    targets_found: int = 0
    ideas_seeded: int = 0
    goals_registered: list[str] = field(default_factory=list)
    meta_memories_written: int = 0
    runs_executed: list[dict[str, Any]] = field(default_factory=list)
    goals_advanced: int = 0
    dry_run: bool = False
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "cycle_id": self.cycle_id,
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "targets_found": self.targets_found,
            "ideas_seeded": self.ideas_seeded,
            "goals_registered": self.goals_registered,
            "meta_memories_written": self.meta_memories_written,
            "runs_executed": self.runs_executed,
            "goals_advanced": self.goals_advanced,
            "dry_run": self.dry_run,
            "errors": self.errors,
        }


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------


class SelfImprovementOrchestrator:
    """Coordinate the full self-improvement loop for SecondBrain."""

    def __init__(
        self,
        *,
        runner: Any,  # brain.autotune.runner.AutotuneRunner
        antahkarana_db: Path | str | None = None,
        grounded_db: Path | str | None = None,
        low_score_threshold: float = 0.5,
        min_regret_count: int = 2,
    ) -> None:
        self._runner = runner
        self._antahkarana_db = Path(antahkarana_db) if antahkarana_db else None
        self._grounded_db = Path(grounded_db) if grounded_db else None
        self._planner = SelfImprovementPlanner(
            antahkarana_db=antahkarana_db,
            autotune_store=runner.store,
            grounded_db=grounded_db,
            low_score_threshold=low_score_threshold,
            min_regret_count=min_regret_count,
        )
        self._meta = MetaLearner(runner.store)

    # ------------------------------------------------------------------
    # Step 1: Diagnose
    # ------------------------------------------------------------------

    def diagnose(self) -> list[ImprovementTarget]:
        """Scan all signal sources and return ranked improvement targets."""
        targets = self._planner.scan()
        log.info("orchestrator: found %d improvement targets", len(targets))
        return targets

    # ------------------------------------------------------------------
    # Step 2: Seed ideas from grounded replay
    # ------------------------------------------------------------------

    def seed_ideas(self, targets: list[ImprovementTarget]) -> int:
        """Inject hypotheses into IdeaMemory for the given improvement targets.

        Two pathways run independently:
          1. ReplayBridge — when a grounded trajectory DB is configured and at
             least one target carries the ``grounded_score`` signal.
          2. LLM idea generator — for any target whose lane has stalled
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

        llm_lanes = {
            t.lane
            for t in targets
            if t.signal_type in {"autotune_failures", "karma_regret", "sankalpa_gap"}
        }
        for lane in llm_lanes:
            lane_targets = [t for t in targets if t.lane == lane]
            try:
                created += self._seed_llm_ideas_for_lane(lane=lane, targets=lane_targets)
            except Exception as exc:
                log.warning("orchestrator: llm idea seeding failed for lane=%s: %s", lane, exc)

        log.info("orchestrator: seeded %d ideas total", created)
        return created

    # ------------------------------------------------------------------
    # LLM-driven idea generation
    # ------------------------------------------------------------------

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

    # ------------------------------------------------------------------
    # Step 3: Register Sankalpa goals for top targets
    # ------------------------------------------------------------------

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

    # ------------------------------------------------------------------
    # Step 4: Meta-learning pass
    # ------------------------------------------------------------------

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

    # ------------------------------------------------------------------
    # Step 5: Execute a targeted autotune run
    # ------------------------------------------------------------------

    def _execute_for_target(
        self,
        target: ImprovementTarget,
        *,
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
            }

        try:
            result = self._runner.run(
                lane=target.lane,
                pack=pack,
                idea=idea_hint,
                dry_run=False,
                ignore_pause=ignore_pause,
            )
            runs = list(result.runs) if hasattr(result, "runs") else []
            promoted = sum(
                1 for item in runs if getattr(item, "status", None) in {"kept", "promoted"}
            )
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
            }
        except Exception as exc:
            log.error("orchestrator: autotune run failed for lane=%s: %s", target.lane, exc)
            run_summary = {
                "lane": target.lane,
                "status": "error",
                "error": str(exc),
                "signal_type": target.signal_type,
            }

        return run_summary

    # ------------------------------------------------------------------
    # Step 6: Advance Sankalpa goal progress after runs
    # ------------------------------------------------------------------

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

    # ------------------------------------------------------------------
    # Full cycle
    # ------------------------------------------------------------------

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

        # 3. Register goals
        result.goals_registered = self.register_goals(targets, top_n=min(max_lanes, 3))

        # 4. Meta-learning
        meta = self.advance_meta_learning()
        result.meta_memories_written = meta.get("chitta_memories_written", 0)

        # 5. Execute runs on top-N distinct lanes
        seen_lanes: set[str] = set()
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
            run_summary = self._execute_for_target(
                target,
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
        log.info(
            "orchestrator: cycle %s complete — targets=%d ideas=%d runs=%d memories=%d",
            cycle_id,
            result.targets_found,
            result.ideas_seeded,
            len(result.runs_executed),
            result.meta_memories_written,
        )
        return result
