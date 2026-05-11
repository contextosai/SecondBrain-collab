"""Marketing Orchestrator — lane.marketing / agent.marketer

Entry point: run_marketer(brief_text, ...) -> MarketingRunResult

Chains sub-agents in order:
1. BriefExtractorAgent
2. AudiencePlannerAgent
3. OfferAndEligibilityAgent
4. CreativeStudioAgent
5. PolicyGuardAgent
6. ExperimentDesignerAgent
7. ExecutionPlannerAgent
8. EvaluatorAgent

Stores decision records + event log entries.
Outputs written to .secondbrain/runs/marketer/<timestamp>_<hash>/
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import BaseModel

from brain.marketing.agents import (
    AudiencePlannerAgent,
    BriefExtractorAgent,
    CreativeStudioAgent,
    EvaluatorAgent,
    ExecutionPlannerAgent,
    ExperimentDesignerAgent,
    OfferAndEligibilityAgent,
    PolicyGuardAgent,
)
from brain.marketing.context_packs import ContextPackCompiler
from brain.marketing.models import (
    CampaignSpec,
    ChannelCreatives,
    EvaluationReport,
    ExecutionPlan,
    GuardrailSpec,
    MarketingRunArtifacts,
)
from brain.marketing.tools import MarketingToolKit

logger = logging.getLogger(__name__)

LANE_ID = "lane.marketing"
AGENT_ID = "agent.marketer"


class MarketingRunResult(BaseModel):
    """Result of a complete marketer run."""

    run_id: str
    campaign_id: str
    mode: str
    dry_run: bool
    artifacts: MarketingRunArtifacts
    run_dir: str | None = None
    duration_ms: int = 0
    error: str | None = None

    def to_summary(self) -> dict[str, Any]:
        """Concise summary for CLI output."""
        spec = self.artifacts.campaign_spec
        eval_report = self.artifacts.evaluation_report

        return {
            "run_id": self.run_id,
            "campaign_id": self.campaign_id,
            "mode": self.mode,
            "dry_run": self.dry_run,
            "channels": [c.channel.value if c.channel else None for c in spec.channels],
            "audience_criteria": spec.audience.criteria if spec.audience else [],
            "offer_type": spec.offer.raw_type if spec.offer else None,
            "lobs": spec.trigger_lobs,
            "guardrails_pass": self.artifacts.guardrails_pass,
            "evaluation": {
                "overall_pass": eval_report.overall_pass if eval_report else None,
                "schema_completeness_pct": eval_report.schema_completeness_pct
                if eval_report
                else None,
                "risk_score": eval_report.risk_score if eval_report else None,
            },
            "needs_clarification": spec.meta.needs_clarification,
            "run_dir": self.run_dir,
            "duration_ms": self.duration_ms,
        }


def run_marketer(
    brief_text: str,
    mode: str = "plan",
    dry_run: bool = True,
    user_id: str | None = None,
    seed: int = 42,
    out_path: Path | None = None,
    simulate: bool = True,
    lineage_override: dict[str, Any] | None = None,
) -> MarketingRunResult:
    """Run the marketer agent end-to-end.

    Args:
        brief_text: 2–6 line marketing brief
        mode: "plan" | "eval" | "execute_mock"
        dry_run: If True, no real sends. Always True by default.
        user_id: Optional user identifier for memory/personalization
        seed: Random seed for reproducible simulation
        out_path: Optional extra output path for campaign_spec.json
        simulate: Run evaluator simulation (seeded)

    Returns:
        MarketingRunResult
    """
    run_id = f"run_{uuid4().hex[:12]}"
    start_ms = int(time.perf_counter() * 1000)
    trace: dict[str, Any] = {
        "run_id": run_id,
        "steps": [],
        "agent_id": AGENT_ID,
        "lane_id": LANE_ID,
    }

    logger.info("[%s] Starting marketer run. mode=%s dry_run=%s", AGENT_ID, mode, dry_run)

    try:
        # --- Determine output directory
        run_dir = _make_run_dir(brief_text, run_id)

        # --- Compile context pack
        t0 = time.perf_counter()
        compiler = ContextPackCompiler()
        context_pack = compiler.compile(brief_text, user_id=user_id)
        _trace_step(trace, "context_pack_compile", t0)

        # --- Step 1: Extract brief
        t0 = time.perf_counter()
        extractor = BriefExtractorAgent()
        spec = extractor.run(brief_text, context_pack)
        _trace_step(trace, "agent.marketer.extractor", t0, {"campaign_id": spec.campaign_id})
        logger.debug(
            "[agent.marketer.extractor] Done. needs_clarification=%d",
            len(spec.meta.needs_clarification),
        )

        # --- Step 2: Refine audience
        t0 = time.perf_counter()
        audience_agent = AudiencePlannerAgent()
        refined_audience = audience_agent.run(spec, context_pack)
        spec = spec.model_copy(update={"audience": refined_audience})
        _trace_step(trace, "agent.marketer.audience_planner", t0)

        # --- Step 3: Finalize offer + eligibility
        t0 = time.perf_counter()
        toolkit = MarketingToolKit()
        offer_agent = OfferAndEligibilityAgent(toolkit=toolkit)
        refined_offer = offer_agent.run(spec, context_pack)
        spec = spec.model_copy(update={"offer": refined_offer})
        _trace_step(trace, "agent.marketer.offer_eligibility", t0)

        # --- Step 4: Generate creatives
        t0 = time.perf_counter()
        creative_agent = CreativeStudioAgent()
        creatives: list[ChannelCreatives] = creative_agent.run(spec, context_pack)
        _trace_step(trace, "agent.marketer.creative_studio", t0, {"channels": len(creatives)})

        # --- Step 5: Policy guard
        t0 = time.perf_counter()
        policy_agent = PolicyGuardAgent()
        guardrails, guardrails_pass, required_fixes = policy_agent.run(
            spec, creatives, context_pack
        )
        _trace_step(
            trace,
            "agent.marketer.policy_guard",
            t0,
            {"guardrails_count": len(guardrails), "pass": guardrails_pass},
        )
        if required_fixes:
            logger.warning("[agent.marketer.policy_guard] Required fixes: %s", required_fixes)

        # --- Step 6: Experiment design
        t0 = time.perf_counter()
        experiment_agent = ExperimentDesignerAgent()
        variation, updated_measurement = experiment_agent.run(spec, context_pack)
        if updated_measurement:
            spec = spec.model_copy(update={"measurement": updated_measurement})
        _trace_step(trace, "agent.marketer.experiment_designer", t0)

        # --- Step 7: Execution plan
        t0 = time.perf_counter()
        exec_agent = ExecutionPlannerAgent()
        execution_plan: ExecutionPlan = exec_agent.run(
            spec, creatives, guardrails, context_pack, dry_run=dry_run
        )
        _trace_step(
            trace, "agent.marketer.execution_planner", t0, {"steps": len(execution_plan.steps)}
        )

        # --- Step 8: Evaluate
        t0 = time.perf_counter()
        evaluator = EvaluatorAgent(seed=seed)
        eval_report: EvaluationReport = evaluator.run(
            spec,
            creatives,
            guardrails,
            guardrails_pass,
            execution_plan,
            variation,
            context_pack,
            simulate=simulate,
        )
        _trace_step(
            trace, "agent.marketer.evaluator", t0, {"overall_pass": eval_report.overall_pass}
        )

        # --- Assemble artifacts
        artifacts = MarketingRunArtifacts(
            campaign_spec=spec,
            creatives=creatives,
            guardrails=guardrails,
            guardrails_pass=guardrails_pass,
            execution_plan=execution_plan,
            evaluation_report=eval_report,
            variation=variation,
            run_dir=str(run_dir),
            trace_summary=trace,
        )

        # --- Write decision records
        decision_ids = _write_decision_records(
            spec,
            guardrails,
            eval_report,
            run_id,
            run_dir,
            lineage_override=lineage_override,
        )
        artifacts = artifacts.model_copy(update={"decision_record_ids": decision_ids})

        # --- Write outputs to run_dir
        _write_artifacts(run_dir, spec, creatives, execution_plan, eval_report, decision_ids, trace)

        # --- Extra output path
        if out_path:
            out_path = Path(out_path)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(spec.model_dump(mode="json"), indent=2))
            logger.info("Wrote campaign_spec.json to %s", out_path)

        # --- Log to event log (best-effort)
        _log_event(spec, run_id, eval_report)

        duration_ms = int(time.perf_counter() * 1000) - start_ms
        logger.info(
            "[%s] Run complete in %dms. pass=%s", AGENT_ID, duration_ms, eval_report.overall_pass
        )

        return MarketingRunResult(
            run_id=run_id,
            campaign_id=spec.campaign_id,
            mode=mode,
            dry_run=dry_run,
            artifacts=artifacts,
            run_dir=str(run_dir),
            duration_ms=duration_ms,
        )

    except Exception as exc:
        logger.exception("[%s] Run failed: %s", AGENT_ID, exc)
        duration_ms = int(time.perf_counter() * 1000) - start_ms
        # Return partial result on error
        empty_spec = CampaignSpec(
            meta=__import__("brain.marketing.models", fromlist=["ExtractionMeta"]).ExtractionMeta(
                raw_brief=brief_text
            )
        )
        return MarketingRunResult(
            run_id=run_id,
            campaign_id=empty_spec.campaign_id,
            mode=mode,
            dry_run=dry_run,
            artifacts=MarketingRunArtifacts(campaign_spec=empty_spec),
            duration_ms=duration_ms,
            error=str(exc),
        )


def _make_run_dir(brief_text: str, run_id: str) -> Path:
    """Create and return the run output directory."""
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    brief_hash = hashlib.md5(brief_text.encode()).hexdigest()[:8]
    run_dir = Path(".secondbrain/runs/marketer") / f"{ts}_{brief_hash}"
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir


def _trace_step(
    trace: dict[str, Any],
    agent_id: str,
    t0: float,
    extra: dict[str, Any] | None = None,
) -> None:
    """Append a trace step entry."""
    latency_ms = int((time.perf_counter() - t0) * 1000)
    step = {"agent": agent_id, "latency_ms": latency_ms}
    if extra:
        step.update(extra)
    trace["steps"].append(step)


def _write_artifacts(
    run_dir: Path,
    spec: CampaignSpec,
    creatives: list[ChannelCreatives],
    execution_plan: ExecutionPlan,
    eval_report: EvaluationReport,
    decision_ids: list[str],
    trace: dict[str, Any],
) -> None:
    """Write all output artifacts to run_dir."""
    (run_dir / "campaign_spec.json").write_text(json.dumps(spec.model_dump(mode="json"), indent=2))
    (run_dir / "creatives.json").write_text(
        json.dumps([c.model_dump(mode="json") for c in creatives], indent=2)
    )
    (run_dir / "execution_plan.json").write_text(
        json.dumps(execution_plan.model_dump(mode="json"), indent=2)
    )
    (run_dir / "evaluation_report.json").write_text(
        json.dumps(eval_report.model_dump(mode="json"), indent=2)
    )
    (run_dir / "trace_summary.json").write_text(json.dumps(trace, indent=2))

    # decision_records.jsonl — written by _write_decision_records, just reference here
    if not (run_dir / "decision_records.jsonl").exists():
        (run_dir / "decision_records.jsonl").write_text("")


def _write_decision_records(
    spec: CampaignSpec,
    guardrails: list[GuardrailSpec],
    eval_report: EvaluationReport,
    run_id: str,
    run_dir: Path,
    *,
    lineage_override: dict[str, Any] | None = None,
) -> list[str]:
    """Write decision records to catalog + JSONL file.

    Records at least 6 decision points:
    1. intent_classification
    2. audience_eligibility
    3. channel_selection
    4. offer_value_rule
    5. hold_promise_allowed
    6. guardrail_pass_fail
    """
    from brain.decisions.record import DecisionStatus, RuntimeDecisionRecord

    lineage = {"run_id": run_id}
    if lineage_override:
        lineage.update(lineage_override)

    records: list[RuntimeDecisionRecord] = []

    # 1. Intent classification
    records.append(
        RuntimeDecisionRecord(
            decision_key="mkt.intent.classification",
            status=DecisionStatus.DECIDED,
            subject_ids=[spec.campaign_id],
            output={"campaign_type": spec.campaign_type, "lobs": spec.trigger_lobs},
            rationale={"brief_summary": spec.brief_summary},
            lineage=lineage,
            metadata={"run_id": run_id, "agent": "agent.marketer.extractor"},
        )
    )

    # 2. Audience eligibility
    records.append(
        RuntimeDecisionRecord(
            decision_key="mkt.audience.eligibility",
            status=DecisionStatus.DECIDED,
            subject_ids=[spec.campaign_id],
            output={
                "criteria": spec.audience.criteria if spec.audience else [],
                "exclude_criteria": spec.audience.exclude_criteria if spec.audience else [],
            },
            rationale={
                "all_users_rejected": "all_users_explicit"
                not in (spec.audience.criteria if spec.audience else [])
            },
            lineage=lineage,
            metadata={"run_id": run_id, "agent": "agent.marketer.audience_planner"},
        )
    )

    # 3. Channel selection + sequencing
    records.append(
        RuntimeDecisionRecord(
            decision_key="mkt.campaign.channel",
            status=DecisionStatus.DECIDED,
            subject_ids=[spec.campaign_id],
            output={
                "channels": [
                    {"channel": c.channel.value if c.channel else None, "order": c.order}
                    for c in spec.channels
                ]
            },
            rationale={"sequence_preserved": True},
            lineage=lineage,
            metadata={"run_id": run_id, "agent": "agent.marketer.extractor"},
        )
    )

    # 4. Offer value rule
    records.append(
        RuntimeDecisionRecord(
            decision_key="mkt.offer.value",
            status=DecisionStatus.DECIDED,
            subject_ids=[spec.campaign_id],
            output={
                "offer_type": spec.offer.raw_type if spec.offer else None,
                "value_rules": spec.offer.value_rules if spec.offer else [],
            },
            rationale={"eligibility_rules": spec.offer.eligibility_rules if spec.offer else []},
            lineage=lineage,
            metadata={"run_id": run_id, "agent": "agent.marketer.offer_eligibility"},
        )
    )

    # 5. Hold promise allowed
    hold_confirmed = spec.offer.hold_confirmed if spec.offer else None
    records.append(
        RuntimeDecisionRecord(
            decision_key="mkt.offer.hold",
            status=DecisionStatus.DECIDED,
            subject_ids=[spec.campaign_id],
            output={
                "hold_confirmed": hold_confirmed,
                "hold_language_allowed": hold_confirmed is True,
            },
            rationale={
                "tool_used": "inventory_hold_tool",
                "result": "confirmed" if hold_confirmed else "not_confirmed",
            },
            lineage=lineage,
            metadata={"run_id": run_id, "agent": "agent.marketer.offer_eligibility"},
        )
    )

    # 6. Guardrail pass/fail
    records.append(
        RuntimeDecisionRecord(
            decision_key="mkt.guardrail.evaluation",
            status=DecisionStatus.DECIDED,
            subject_ids=[spec.campaign_id],
            output={
                "guardrails_pass": eval_report.guardrails_satisfied,
                "risk_score": eval_report.risk_score,
                "overall_pass": eval_report.overall_pass,
            },
            rationale={
                "guardrail_types": [g.type.value for g in guardrails],
                "block_count": sum(1 for g in guardrails if g.severity == "block"),
            },
            lineage=lineage,
            metadata={"run_id": run_id, "agent": "agent.marketer.policy_guard"},
        )
    )

    # Write to JSONL
    jsonl_path = run_dir / "decision_records.jsonl"
    with jsonl_path.open("w") as f:
        for r in records:
            f.write(json.dumps(r.to_dict()) + "\n")

    # Persist to decision store (best-effort)
    _persist_decision_records(records)

    return [r.record_id for r in records]


def _persist_decision_records(records: list[Any]) -> None:
    """Persist decision records to SQLite store (best-effort)."""
    try:
        from brain.config import get_settings
        from brain.decisions.store import RuntimeDecisionStore

        db_path = get_settings().paths.runtime_db_path
        if not db_path.exists():
            return

        store = RuntimeDecisionStore(db_path=db_path)
        for record in records:
            try:
                store.emit(record)
            except Exception:
                pass  # Best-effort
    except Exception:
        pass  # Best-effort; never fail run due to persistence


def _log_event(spec: CampaignSpec, run_id: str, eval_report: EvaluationReport) -> None:
    """Log marketer run to event log (best-effort)."""
    try:
        from brain.config import get_settings
        from brain.state import EventLog

        db_path = get_settings().paths.runtime_db_path
        if not db_path.exists():
            return

        el = EventLog(db_path=db_path, use_write_queue=False)
        el.log_event(
            event_type="marketer.run",
            actor=AGENT_ID,
            inputs={"brief_length": len(spec.brief_summary or ""), "campaign_id": spec.campaign_id},
            outputs={
                "overall_pass": eval_report.overall_pass,
                "risk_score": eval_report.risk_score,
                "run_id": run_id,
            },
            status="completed" if eval_report.overall_pass else "warning",
        )
    except Exception:
        pass  # Best-effort; never fail run due to logging
