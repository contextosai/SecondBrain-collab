"""Data Agent — unified interface layer over context, SQL, and workflow systems.

Accepts a natural-language question and:
  1. Classifies intent (sql / workflow / synthesis / code)
  2. Fetches compiled runtime context from promoted knowledge first, with bounded backfill
  3. Routes to appropriate subsystems via CodifiedContextService
  4. Executes SQL when data questions detected (via ExecutionGuard)
  5. Runs named workflows when requested (via WorkflowRunner)
  6. Synthesizes a grounded LLM answer using all retrieved context
  7. Persists the event to the audit log
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from brain.config import Settings
from brain.context.models import ContextPyramidResult, RetrievalQuery
from brain.context.retriever import ContextRetriever
from brain.data_agent.catalog import SemanticCatalog, build_semantic_catalog
from brain.data_agent.intent import (
    ClassifiedIntent,
    QueryIntent,
    classify_query_hybrid,
)
from brain.data_agent.prompt import build_user_prompt, get_system_messages
from brain.data_agent.retrieval import ContextPipeline, augment_question, build_hybrid_retriever
from brain.data_agent.semantic import SemanticAnalysisPlan, build_semantic_plan
from brain.eval import generate_with_prompt
from brain.kernel import RunBudget, RunContext
from brain.prompts import PromptStore
from brain.readiness_guidance import no_context_guidance
from brain.state import EventLog, VectorStore

_PROMPT_STORE = PromptStore(allow_overrides=False)


@dataclass
class AgenticStep:
    step_id: str
    action: str
    args: dict[str, Any] = field(default_factory=dict)
    success_criteria: str = ""


@dataclass
class AgenticPlan:
    steps: list[AgenticStep]
    max_iterations: int = 1
    planner: str = "deterministic"


@dataclass(frozen=True)
class ActionRequest:
    kind: str
    title: str
    rationale: str


@dataclass
class DataAgentResult:
    """Result returned by DataAgent.answer().

    Transparency fields mirror OpenAI's design: every answer ships with
    the assumptions made, corrections applied, and execution plan taken,
    so users can verify rather than blindly trust.
    """

    question: str
    answer: str
    intent: str
    context_items_used: int
    sql_executed: bool
    workflow_run: bool
    workflow_id: str | None
    run_id: str
    sources: list[str] = field(default_factory=list)
    data_rows: int = 0
    anomalies: list[str] = field(default_factory=list)
    confidence: float = 0.0
    confidence_reasons: list[str] = field(default_factory=list)
    # Transparency: what did the agent assume / correct / do?
    assumptions: list[str] = field(default_factory=list)
    corrections: list[dict[str, Any]] = field(default_factory=list)
    semantic_plan: dict[str, Any] = field(default_factory=dict)
    analysis_artifacts: dict[str, Any] = field(default_factory=dict)
    suggested_actions: list[dict[str, Any]] = field(default_factory=list)
    action_results: list[dict[str, Any]] = field(default_factory=list)
    verification_checks: list[dict[str, Any]] = field(default_factory=list)
    packaging_profile: dict[str, Any] = field(default_factory=dict)
    plan: str = ""
    agentic: bool = False
    iterations: int = 1
    intent_strategy: str = "heuristic"
    step_artifacts: list[dict[str, Any]] = field(default_factory=list)
    debug: dict[str, Any] = field(default_factory=dict)
    degraded: bool = False
    degradation_reason: str | None = None
    provider_failures: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "answer": self.answer,
            "intent": self.intent,
            "context_items_used": self.context_items_used,
            "sql_executed": self.sql_executed,
            "workflow_run": self.workflow_run,
            "workflow_id": self.workflow_id,
            "run_id": self.run_id,
            "sources": self.sources,
            "data_rows": self.data_rows,
            "anomalies": self.anomalies,
            "confidence": self.confidence,
            "confidence_reasons": self.confidence_reasons,
            "assumptions": self.assumptions,
            "corrections": self.corrections,
            "semantic_plan": self.semantic_plan,
            "analysis_artifacts": self.analysis_artifacts,
            "suggested_actions": self.suggested_actions,
            "action_results": self.action_results,
            "verification_checks": self.verification_checks,
            "packaging_profile": self.packaging_profile,
            "plan": self.plan,
            "agentic": self.agentic,
            "iterations": self.iterations,
            "intent_strategy": self.intent_strategy,
            "step_artifacts": self.step_artifacts,
            "degraded": self.degraded,
            "degradation_reason": self.degradation_reason,
            "provider_failures": self.provider_failures,
        }


class DataAgent:
    """Unified interface layer over SecondBrain's context, SQL, and workflow systems.

    Usage::

        agent = DataAgent(settings=settings, event_log=event_log)
        result = agent.answer("What are the top 5 tool calls this week?")
        print(result.answer)
    """

    def __init__(
        self,
        settings: Settings,
        event_log: EventLog,
        *,
        context_retriever: ContextRetriever | None = None,
        vector_store: VectorStore | None = None,
        provider_name: str | None = None,
        model: str | None = None,
        db_path: Path | None = None,
        top_k: int = 12,
        token_budget: int = 3600,
        agentic_mode: str = "auto",
        max_iterations: int = 2,
        llm_intent: bool = True,
    ):
        self.settings = settings
        self.event_log = event_log
        self.db_path = Path(db_path or settings.paths.db_path)
        self.top_k = top_k
        self.token_budget = token_budget
        self._provider_name = provider_name
        self._model = model
        self.agentic_mode = (agentic_mode or "auto").strip().lower()
        self.max_iterations = max(1, int(max_iterations))
        self.llm_intent = bool(llm_intent)
        self._memory_retriever = self._build_memory_retriever()
        self._ontology = self._build_ontology_service()
        self._semantic_catalog = self._build_semantic_catalog()

        # Build vector store if not supplied
        _vs = vector_store or VectorStore(
            settings.paths.chroma_dir,
            model_name=settings.retrieval.embedding_model,
            fallback_model_names=list(settings.retrieval.embedding_fallback_models),
        )
        self._vector_store = _vs
        self._hybrid_retriever = build_hybrid_retriever(settings, _vs, self.top_k)

        # Context retriever (6-layer pyramid — lazy memory init)
        self.context_retriever = context_retriever or ContextRetriever(
            db_path=self.db_path,
            vector_store=_vs,
            memory_retriever=self._memory_retriever,
        )

        # SQL execution guard (lazy import to avoid heavy deps at module level)
        self._guard = None
        self._tool_executor = None
        self._action_executor = None
        self._support_executor = None
        self._shared_runtime = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def answer(self, question: str, *, session_id: str | None = None) -> DataAgentResult:
        """Answer a natural-language question using all available context layers.

        Returns a DataAgentResult with full transparency: assumptions made,
        corrections applied, execution plan taken, and cited sources.
        """
        run_id = f"da:{uuid.uuid4().hex[:12]}"
        session_id = session_id or run_id

        # Kernel RunContext — per-request governance envelope with budget tracking
        kernel_ctx = RunContext(
            run_id=run_id,
            session_id=session_id,
            agent_name="data_agent",
            intent=question[:100],
            budget=RunBudget(
                max_tool_calls=15,
                max_prompt_tokens=self.token_budget + 1000,
            ),
        )

        provider = self._get_provider()
        classified = self._classify_intent(question, provider)
        semantic_plan = self._resolve_semantics(question, classified)

        plan_steps = [
            f"intent={classified.intent.value} ({classified.strategy}, confidence={classified.confidence:.0%})",  # noqa: E501
            (
                "semantic="
                f"{semantic_plan.analysis_type}"
                f" sources={len(semantic_plan.candidate_sources)}"
                f" confidence={semantic_plan.confidence:.0%}"
            ),
        ]
        agentic_enabled = self._should_run_agentic(question, classified, semantic_plan)
        plan_debug: list[dict[str, Any]] = []
        if self._should_use_shared_runtime_path(question, classified, semantic_plan, provider):
            execution = self._execute_shared_runtime(
                question=question,
                run_id=run_id,
                session_id=session_id,
                classified=classified,
                semantic_plan=semantic_plan,
                kernel_ctx=kernel_ctx,
            )
            plan_steps.append(
                f"planner={execution.get('planner', 'shared-runtime')} "
                f"steps={len(execution.get('runtime_plan', []))}"
            )
            plan_debug = execution.get("runtime_plan", [])
        else:
            plan = self._build_agentic_plan(
                question=question,
                classified=classified,
                semantic_plan=semantic_plan,
                provider=provider if agentic_enabled else None,
            )
            plan_steps.append(f"planner={plan.planner} steps={len(plan.steps)}")
            plan_debug = [s.__dict__ for s in plan.steps]
            execution = self._execute_agentic_plan(
                question=question,
                run_id=run_id,
                session_id=session_id,
                classified=classified,
                semantic_plan=semantic_plan,
                plan=plan,
                kernel_ctx=kernel_ctx,
                agentic_enabled=agentic_enabled,
                provider=provider if agentic_enabled else None,
            )

        context = execution["context"]
        subsystem_hints = execution["subsystem_hints"]
        sql_result = execution["sql_result"]
        workflow_summary = execution["workflow_summary"]
        workflow_id = execution["workflow_id"]
        answer_text = execution["answer"]
        all_assumptions = execution["assumptions"]
        all_corrections = execution["corrections"]
        verification_checks = execution["verification_checks"]
        analysis_artifacts = execution["analysis_artifacts"]
        packaging_profile = execution.get("packaging_profile") or {}
        step_artifacts = execution["step_artifacts"]
        iterations = execution["iterations"]
        synthesis_meta = execution.get("synthesis_meta") or {}
        plan_steps.extend(execution["plan_steps"])

        # 6. Collect source citations
        sources = [f"{item.layer.value}:{item.source_uri or item.id}" for item in context.items]

        # 7. Default assumptions (always disclose what the agent inferred)
        if not all_assumptions and classified.confidence < 0.80:
            all_assumptions.append(
                f"Intent classified as '{classified.intent.value}' with "
                f"{classified.confidence:.0%} confidence — may have misclassified."
            )
        if not context.items:
            all_assumptions.append(f"No promoted runtime context found — {no_context_guidance()}")
        all_assumptions.extend(
            [
                f"Semantic ambiguity detected: {flag.replace('_', ' ')}"
                for flag in semantic_plan.ambiguity_flags[:3]
            ]
        )

        confidence, confidence_reasons = self._score_confidence(
            classified=classified,
            semantic_plan=semantic_plan,
            context=context,
            sql_result=sql_result,
            verification_checks=verification_checks,
        )

        suggested_actions = self._suggest_actions(
            question=question,
            semantic_plan=semantic_plan,
            sql_result=sql_result,
            analysis_artifacts=analysis_artifacts,
            verification_checks=verification_checks,
            packaging_profile=packaging_profile,
        )
        action_requests = self._extract_action_requests(
            question=question,
            suggested_actions=suggested_actions,
        )
        action_results = self._execute_actions(
            action_requests=action_requests,
            kernel_ctx=kernel_ctx,
            question=question,
            semantic_plan=semantic_plan,
            sql_result=sql_result,
            analysis_artifacts=analysis_artifacts,
            verification_checks=verification_checks,
            confidence=confidence,
            run_id=run_id,
        )
        if action_results:
            answer_text = self._append_action_outcome(answer_text, action_results)

        self._learn_from_outcomes(
            question=question,
            semantic_plan=semantic_plan,
            analysis_artifacts=analysis_artifacts,
            verification_checks=verification_checks,
            action_results=action_results,
            run_id=run_id,
            confidence=confidence,
        )

        # 8. Audit log
        self.event_log.log_event(
            event_type="data_agent.answer",
            actor="data_agent",
            inputs={"question": question[:500], "intent": classified.intent.value},
            outputs={
                "run_id": run_id,
                "context_items": len(context.items),
                "sql_executed": sql_result is not None,
                "corrections": len(all_corrections),
                "answer_len": len(answer_text),
                "agentic": agentic_enabled,
                "iterations": iterations,
                "analysis_type": semantic_plan.analysis_type,
                "confidence": confidence,
            },
            status="completed",
        )

        anomaly_strs = [str(a) for a in (sql_result or {}).get("anomalies", [])]

        return DataAgentResult(
            question=question,
            answer=answer_text,
            intent=classified.intent.value,
            context_items_used=len(context.items),
            sql_executed=sql_result is not None,
            workflow_run=workflow_summary is not None,
            workflow_id=workflow_id,
            run_id=run_id,
            sources=sources,
            data_rows=len((sql_result or {}).get("rows", [])),
            anomalies=anomaly_strs,
            confidence=confidence,
            confidence_reasons=confidence_reasons,
            assumptions=all_assumptions,
            corrections=all_corrections,
            semantic_plan=semantic_plan.to_dict(),
            analysis_artifacts=analysis_artifacts,
            suggested_actions=suggested_actions,
            action_results=action_results,
            verification_checks=verification_checks,
            packaging_profile=packaging_profile,
            plan=" → ".join(plan_steps),
            agentic=agentic_enabled,
            iterations=iterations,
            intent_strategy=classified.strategy,
            step_artifacts=step_artifacts,
            degraded=bool(
                synthesis_meta.get("degraded") or context.debug.get("retrieval_degraded")
            ),
            degradation_reason=(
                synthesis_meta.get("degradation_reason")
                or context.debug.get("retrieval_degradation_reason")
            ),
            provider_failures=list(synthesis_meta.get("provider_failures") or []),
            debug={
                "context_debug": context.debug,
                "classified_confidence": classified.confidence,
                "classified_strategy": classified.strategy,
                "subsystem_hints": subsystem_hints,
                "semantic_plan": semantic_plan.to_dict(),
                "semantic_catalog": self._semantic_catalog.to_dict(),
                "analysis_artifacts": analysis_artifacts,
                "packaging_profile": packaging_profile,
                "suggested_actions": suggested_actions,
                "action_results": action_results,
                "agentic_steps": plan_debug,
                "budget": kernel_ctx.budget.to_dict(),
                "synthesis_meta": synthesis_meta,
            },
        )

    def _should_use_shared_runtime_path(
        self,
        question: str,
        classified: ClassifiedIntent,
        semantic_plan: SemanticAnalysisPlan,
        provider: Any | None,
    ) -> bool:
        if provider is None:
            return False
        lower = question.lower()
        if semantic_plan.needs_python:
            return True
        if semantic_plan.analysis_type in {
            "comparison",
            "diagnostic",
            "cohort",
            "funnel",
            "experiment",
        }:
            return True
        if semantic_plan.audience in {"vp", "cfo"}:
            return True
        if len(semantic_plan.candidate_sources) > 1:
            return True
        if classified.confidence < 0.75:
            return True
        return any(
            token in lower for token in ("investigate", "diagnose", "root cause", "step by step")
        )

    def _get_provider(self):
        """Return configured provider, or None when unavailable.

        Priority: explicit _provider_name > chat.default_provider >
        resilience.providers[0] > "anthropic".
        """
        try:
            from brain.providers import make_provider

            provider_name = self._provider_name
            model = self._model

            # Honour the user's chat default_provider when no explicit override was
            # given. default_model belongs to that provider, however it was picked.
            chat_cfg = getattr(self.settings, "chat", None)
            if chat_cfg and getattr(chat_cfg, "default_provider", None):
                provider_name = provider_name or chat_cfg.default_provider
                if not model and provider_name == chat_cfg.default_provider:
                    model = getattr(chat_cfg, "default_model", None)

            if not provider_name:
                provider_name = (
                    self.settings.resilience.providers[0]
                    if self.settings.resilience.providers
                    else "anthropic"
                )

            return make_provider(provider_name, model or None)
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return None

    def _build_memory_retriever(self):
        if not getattr(self.settings, "memory", None) or not self.settings.memory.enabled:
            return None
        try:
            from brain.memory import MemoryPolicy, MemoryRetriever, MemorySemanticIndex, MemoryStore
            from brain.memory.indexes import resolve_persist_root

            semantic_index = MemorySemanticIndex(
                resolve_persist_root(self.settings) / "memory",
                model_name=self.settings.retrieval.embedding_model,
                fallback_model_names=list(self.settings.retrieval.embedding_fallback_models),
            )
            store = MemoryStore(
                self.db_path,
                event_log=self.event_log,
                semantic_index=semantic_index,
            )
            return MemoryRetriever(
                store,
                policy=MemoryPolicy(self.settings.memory),
                semantic_index=semantic_index,
                token_budget=self.settings.memory.token_budget,
                topk_semantic=self.settings.memory.retrieval.topk_semantic,
                topk_fts=self.settings.memory.retrieval.topk_fts,
            )
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return None

    def _build_ontology_service(self):
        try:
            from brain.ontology.service import OntologyService

            return OntologyService(self.db_path)
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return None

    def _build_semantic_catalog(self) -> SemanticCatalog:
        candidate_dirs = [
            self.settings.paths.state_dir.parent / "ops" / "cards",
            self.settings.paths.state_dir.parent.parent / "ops" / "cards",
            Path.cwd() / "ops" / "cards",
        ]
        for cards_dir in candidate_dirs:
            try:
                if cards_dir.exists():
                    return build_semantic_catalog(
                        cards_dir=cards_dir,
                        available_sources=self._list_data_sources(),
                    )
            except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
                continue
        return SemanticCatalog()

    def _classify_intent(self, question: str, provider: Any | None) -> ClassifiedIntent:
        return classify_query_hybrid(
            question,
            provider=provider,
            llm_enabled=self.llm_intent,
            event_log=self.event_log,
        )

    def _resolve_semantics(
        self,
        question: str,
        classified: ClassifiedIntent,
    ) -> SemanticAnalysisPlan:
        expansions: list[str] = []
        if self._ontology is not None:
            try:
                expansions = self._ontology.expand_query_terms(question, max_expansions=5)
            except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
                expansions = []
        plan = build_semantic_plan(
            question,
            classified,
            query_expansions=expansions,
            available_sources=self._list_data_sources(),
        )
        plan = self._apply_catalog_semantics(question, plan)
        return self._apply_learned_analysis_preferences(question, plan)

    def _should_run_agentic(
        self,
        question: str,
        classified: ClassifiedIntent,
        semantic_plan: SemanticAnalysisPlan,
    ) -> bool:
        """Gate for agentic planning/execution mode."""
        mode = self.agentic_mode
        if mode in {"off", "false", "0"}:
            return False
        if mode in {"on", "true", "1"}:
            return True
        # auto mode
        q = question.lower()
        if classified.intent in {QueryIntent.SQL, QueryIntent.WORKFLOW} or semantic_plan.needs_sql:
            return True
        if classified.confidence < 0.75:
            return True
        return any(
            token in q
            for token in (
                "and then",
                "compare",
                "diagnose",
                "investigate",
                "multi-step",
                "step by step",
            )
        )

    def _build_agentic_plan(
        self,
        *,
        question: str,
        classified: ClassifiedIntent,
        semantic_plan: SemanticAnalysisPlan,
        provider: Any | None,
    ) -> AgenticPlan:
        fallback = self._deterministic_plan_for_intent(classified, semantic_plan)
        if provider is None:
            return fallback

        try:
            runtime = generate_with_prompt(
                provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="data_agent.agentic_plan",
                variables={
                    "question": question,
                    "intent": classified.intent.value,
                    "intent_confidence": f"{classified.confidence:.2f}",
                    "workflow_id": classified.workflow_id or "",
                    "semantic_plan_json": json.dumps(semantic_plan.to_dict(), default=str),
                    "fallback_steps_json": json.dumps([s.__dict__ for s in fallback.steps]),
                },
                tools=[],
                tool_choice="none",
                request_text=question,
                context_text=json.dumps(semantic_plan.to_dict(), default=str),
                callsite="data_agent.agentic_plan",
                event_log=self.event_log,
            )
            raw = runtime.result.text
            plan = self._parse_agentic_plan(raw or "")
            if plan is None:
                return fallback
            return plan
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return fallback

    def _deterministic_plan_for_intent(
        self,
        classified: ClassifiedIntent,
        semantic_plan: SemanticAnalysisPlan,
    ) -> AgenticPlan:
        steps = [
            AgenticStep(
                step_id="s0",
                action="resolve_semantics",
                success_criteria="Metric, grain, and source candidates resolved",
            ),
            AgenticStep(
                step_id="s1",
                action="retrieve_context",
                success_criteria="Context fetched",
            ),
            AgenticStep(
                step_id="s2",
                action="route_subsystems",
                success_criteria="Subsystem hints generated",
            ),
        ]
        if classified.intent == QueryIntent.SQL or semantic_plan.needs_sql:
            if semantic_plan.candidate_sources:
                steps.append(
                    AgenticStep(
                        step_id="s3",
                        action="inspect_data",
                        args={"source": semantic_plan.candidate_sources[0]},
                        success_criteria="Candidate source inspected",
                    )
                )
            steps.append(
                AgenticStep(
                    step_id=f"s{len(steps) + 1}",
                    action="execute_sql",
                    success_criteria="Data rows or schema hint returned",
                )
            )
            steps.append(
                AgenticStep(
                    step_id=f"s{len(steps) + 1}",
                    action="analyze_results",
                    success_criteria="Result summary and packaging cues recorded",
                )
            )
            steps.append(
                AgenticStep(
                    step_id=f"s{len(steps) + 1}",
                    action="verify_results",
                    success_criteria="Result quality checks recorded",
                )
            )
        elif classified.intent == QueryIntent.WORKFLOW:
            steps.append(
                AgenticStep(
                    step_id=f"s{len(steps) + 1}",
                    action="run_workflow",
                    args={"workflow_id": classified.workflow_id} if classified.workflow_id else {},
                    success_criteria="Workflow summary returned",
                )
            )
        steps.append(
            AgenticStep(
                step_id=f"s{len(steps) + 1}",
                action="synthesize",
                success_criteria="Grounded answer produced",
            )
        )
        return AgenticPlan(steps=steps, max_iterations=1, planner="deterministic")

    def _parse_agentic_plan(self, text: str) -> AgenticPlan | None:
        data = self._extract_json(text)
        if not isinstance(data, dict):
            return None
        raw_steps = data.get("steps", [])
        if not isinstance(raw_steps, list):
            return None

        allowed_actions = {
            "resolve_semantics",
            "retrieve_context",
            "route_subsystems",
            "inspect_data",
            "execute_sql",
            "analyze_results",
            "run_workflow",
            "verify_results",
            "synthesize",
        }
        steps: list[AgenticStep] = []
        for i, raw in enumerate(raw_steps[:8], start=1):
            if not isinstance(raw, dict):
                continue
            action = str(raw.get("action", "")).strip()
            if action not in allowed_actions:
                continue
            args = raw.get("args", {})
            if not isinstance(args, dict):
                args = {}
            steps.append(
                AgenticStep(
                    step_id=str(raw.get("step_id", f"s{i}")),
                    action=action,
                    args=args,
                    success_criteria=str(raw.get("success_criteria", "")),
                )
            )

        if not steps:
            return None

        # Enforce guardrails: context first, synthesize last.
        if not any(s.action == "retrieve_context" for s in steps):
            steps.insert(0, AgenticStep(step_id="s0", action="retrieve_context"))
        synth_steps = [s for s in steps if s.action == "synthesize"]
        if not synth_steps:
            steps.append(AgenticStep(step_id=f"s{len(steps) + 1}", action="synthesize"))
        else:
            last_synth = synth_steps[-1]
            steps = [s for s in steps if s is not last_synth]
            steps.append(last_synth)

        raw_iters = data.get("max_iterations", 1)
        try:
            max_iterations = int(raw_iters)
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            max_iterations = 1
        max_iterations = max(1, min(self.max_iterations, max_iterations))
        return AgenticPlan(steps=steps, max_iterations=max_iterations, planner="llm")

    def _execute_shared_runtime(
        self,
        *,
        question: str,
        run_id: str,
        session_id: str,
        classified: ClassifiedIntent,
        semantic_plan: SemanticAnalysisPlan,
        kernel_ctx: RunContext,
    ) -> dict[str, Any]:
        from brain.agent.agentic import _AgenticCritic, _execute_plan
        from brain.kernel.contracts import SafetyClass
        from brain.kernel.tooling.registry import ToolRegistry
        from brain.providers.router import ModelRouter
        from brain.tasks.llm_planner import LLMPlanner
        from brain.tasks.model import Critique, PlanStep

        state: dict[str, Any] = {
            "context": self._empty_context(question, classified.intent.value),
            "subsystem_hints": [],
            "sql_result": None,
            "data_profile": None,
            "workflow_summary": None,
            "workflow_id": classified.workflow_id,
            "assumptions": [],
            "corrections": [],
            "analysis_artifacts": {},
            "verification_checks": [],
            "packaging_profile": {},
            "answer": "",
            "synthesis_meta": {},
            "context_pack": None,
        }

        registry = ToolRegistry()

        def _register(tool_id: str, fn, description: str) -> None:
            registry.register_fn(
                tool_id=tool_id,
                name=tool_id.replace("_", " ").title(),
                fn=fn,
                safety_class=SafetyClass.READ_ONLY,
                description=description,
            )

        def resolve_semantics(**kwargs: Any) -> dict[str, Any]:
            del kwargs
            return {
                "analysis_type": semantic_plan.analysis_type,
                "metrics": semantic_plan.metrics,
                "sources": semantic_plan.candidate_sources,
            }

        def retrieve_context(**kwargs: Any) -> dict[str, Any]:
            del kwargs
            state["context"] = self._fetch_context(question, classified, semantic_plan)
            return {"context_items": len(state["context"].items)}

        def route_subsystems(**kwargs: Any) -> dict[str, Any]:
            del kwargs
            state["subsystem_hints"] = self._get_subsystem_hints(question, semantic_plan)
            return {"subsystems": state["subsystem_hints"][:3]}

        def inspect_data(**kwargs: Any) -> dict[str, Any]:
            state["data_profile"] = self._inspect_candidate_sources(
                kwargs, semantic_plan, kernel_ctx
            )
            return {"inspections": (state["data_profile"] or {}).get("source_count", 0)}

        def execute_sql(**kwargs: Any) -> dict[str, Any]:
            state["sql_result"] = self._execute_sql_step(
                question,
                kwargs,
                kernel_ctx,
                semantic_plan=semantic_plan,
                data_profile=state.get("data_profile"),
            )
            state["assumptions"].extend((state["sql_result"] or {}).get("assumptions", []))
            state["corrections"].extend((state["sql_result"] or {}).get("corrections", []))
            if (state["sql_result"] or {}).get("error"):
                raise RuntimeError(str(state["sql_result"]["error"]))
            return {
                "rows": len((state["sql_result"] or {}).get("rows", [])),
                "execution_path": (state["sql_result"] or {}).get("execution_path", "sqlite"),
            }

        def analyze_results(**kwargs: Any) -> dict[str, Any]:
            del kwargs
            state["analysis_artifacts"] = self._analyze_sql_result(
                question=question,
                semantic_plan=semantic_plan,
                sql_result=state.get("sql_result"),
            )
            return dict(state["analysis_artifacts"] or {})

        def verify_results(**kwargs: Any) -> dict[str, Any]:
            del kwargs
            state["verification_checks"] = self._verify_sql_result(
                question=question,
                semantic_plan=semantic_plan,
                sql_result=state.get("sql_result"),
                data_profile=state.get("data_profile"),
                kernel_ctx=kernel_ctx,
            )
            return {"checks": len(state["verification_checks"] or [])}

        def build_context_pack(**kwargs: Any) -> dict[str, Any]:
            del kwargs
            tool_result = self._support_executor_instance().execute(
                kernel_ctx,
                tool_id="context_pack.build",
                args={
                    "subject": question[:200],
                    "sources": semantic_plan.candidate_sources[:3],
                    "pack_type": f"data_agent.{semantic_plan.audience}",
                    "top_k": 8,
                    "budget_tokens": min(self.token_budget, 4000),
                },
            )
            if not tool_result.success:
                raise RuntimeError(
                    str(getattr(tool_result, "error_message", "context pack build failed"))
                )
            state["context_pack"] = dict(tool_result.data or {})
            return {
                "facts": len((state["context_pack"] or {}).get("facts") or []),
                "open_tasks": len((state["context_pack"] or {}).get("open_tasks") or []),
                "recent_decisions": len(
                    (state["context_pack"] or {}).get("recent_decisions") or []
                ),
            }

        def run_workflow(**kwargs: Any) -> dict[str, Any]:
            requested_id = (
                str(kwargs.get("workflow_id") or state.get("workflow_id") or "").strip() or None
            )
            state["workflow_summary"], state["workflow_id"] = self._run_workflow(
                question,
                requested_id,
                session_id,
            )
            if state["workflow_summary"] and not state["workflow_summary"].get("error"):
                wf_steps = state["workflow_summary"].get("steps") or {}
                state["sql_result"] = {
                    "columns": ["step", "status"],
                    "rows": [[k, str(v)[:200]] for k, v in wf_steps.items()],
                    "anomalies": [],
                    "note": f"Workflow '{state['workflow_id']}' completed",
                }
                return {"workflow_id": state["workflow_id"], "steps": len(wf_steps)}
            raise RuntimeError(
                str((state["workflow_summary"] or {}).get("error") or "workflow failed")
            )

        def synthesize(**kwargs: Any) -> dict[str, Any]:
            del kwargs
            state["packaging_profile"] = self._derive_packaging_profile(
                semantic_plan=semantic_plan,
                verification_checks=state.get("verification_checks") or [],
            )
            state["answer"], state["synthesis_meta"] = self._synthesize(
                question,
                state["context"],
                state.get("sql_result"),
                state.get("subsystem_hints") or [],
                run_id=run_id,
                semantic_plan=semantic_plan,
                analysis_artifacts=state.get("analysis_artifacts") or {},
                verification_checks=state.get("verification_checks") or [],
                context_pack=state.get("context_pack"),
                packaging_profile=state.get("packaging_profile") or {},
            )
            return {"answer_preview": state["answer"][:240]}

        _register("resolve_semantics", resolve_semantics, "Resolve semantic frame.")
        _register("retrieve_context", retrieve_context, "Retrieve grounded context.")
        _register("route_subsystems", route_subsystems, "Route relevant subsystems.")
        _register("inspect_data", inspect_data, "Inspect candidate datasets.")
        _register("execute_sql", execute_sql, "Execute deterministic or generated SQL.")
        _register("analyze_results", analyze_results, "Analyze returned rows.")
        _register(
            "verify_results", verify_results, "Verify analytical quality and policy coverage."
        )
        _register("build_context_pack", build_context_pack, "Build role-aware context pack.")
        _register("run_workflow", run_workflow, "Run a workflow request.")
        _register("synthesize", synthesize, "Package the final answer.")

        available_tool_ids = registry.list_ids()
        router = ModelRouter(override_provider=self._provider_name, override_model=self._model)
        planner = LLMPlanner(router=router)
        fallback = self._shared_deterministic_plan(classified, semantic_plan)
        goal = (
            f"Question: {question}\n"
            f"Intent: {classified.intent.value}\n"
            f"Semantic plan: {json.dumps(semantic_plan.to_dict(), default=str)}\n"
            f"Available tools: {available_tool_ids}\n"
            "Prefer data-aware, verifiable, minimal-step plans."
        )
        try:
            planned = planner.plan(
                goal,
                kernel_ctx,
                available_tool_ids=available_tool_ids,
                max_iterations=min(self.max_iterations, 2),
            )
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            planned = fallback
        plan = self._normalize_shared_plan(planned, fallback)
        critic = _AgenticCritic(router=router, critic_tier="fast")
        artifacts = []
        extra_steps: list[PlanStep] | None = None
        critique = Critique(plan_id=plan.plan_id, passed=False)
        parallel_steps = 0
        iterations = 1

        for iteration in range(1, min(plan.max_iterations, self.max_iterations) + 1):
            iterations = iteration
            artifacts, parallel_count = _execute_plan(
                plan,
                kernel_ctx,
                registry,
                False,
                extra_steps,
            )
            parallel_steps += parallel_count
            critique = critic.critique(plan, artifacts, kernel_ctx, iteration=iteration, goal=goal)
            if critique.passed or not critique.repair_steps:
                break
            extra_steps = critique.repair_steps[:3]

        if not state.get("answer"):
            state["packaging_profile"] = self._derive_packaging_profile(
                semantic_plan=semantic_plan,
                verification_checks=state.get("verification_checks") or [],
            )
            state["answer"], state["synthesis_meta"] = self._synthesize(
                question,
                state["context"],
                state.get("sql_result"),
                state.get("subsystem_hints") or [],
                run_id=run_id,
                semantic_plan=semantic_plan,
                analysis_artifacts=state.get("analysis_artifacts") or {},
                verification_checks=state.get("verification_checks") or [],
                context_pack=state.get("context_pack"),
                packaging_profile=state.get("packaging_profile") or {},
            )

        step_artifacts = [
            {
                "step_id": artifact.step_id,
                "action": next(
                    (
                        step.tool_id or step.description
                        for step in plan.steps
                        if step.step_id == artifact.step_id
                    ),
                    artifact.step_id,
                ),
                "ok": artifact.ok,
                "error": artifact.error,
                "summary": artifact.text_output[:400],
            }
            for artifact in artifacts
        ]
        plan_steps = [
            f"shared:{artifact.step_id}:{'ok' if artifact.ok else 'failed'}"
            for artifact in artifacts
        ]
        if critique.failures:
            plan_steps.extend(f"critic:{failure}" for failure in critique.failures[:3])

        return {
            "context": state["context"],
            "subsystem_hints": state["subsystem_hints"],
            "sql_result": state.get("sql_result"),
            "workflow_summary": state.get("workflow_summary"),
            "workflow_id": state.get("workflow_id"),
            "assumptions": state["assumptions"],
            "corrections": state["corrections"],
            "analysis_artifacts": state["analysis_artifacts"],
            "verification_checks": state["verification_checks"],
            "packaging_profile": state.get("packaging_profile") or {},
            "answer": state["answer"],
            "synthesis_meta": state.get("synthesis_meta") or {},
            "step_artifacts": step_artifacts,
            "plan_steps": plan_steps,
            "iterations": iterations,
            "planner": "shared-runtime",
            "runtime_plan": [step.model_dump(mode="json") for step in plan.steps],
            "parallel_steps": parallel_steps,
            "critique": critique.model_dump(mode="json"),
        }

    def _shared_deterministic_plan(
        self,
        classified: ClassifiedIntent,
        semantic_plan: SemanticAnalysisPlan,
    ):
        from brain.tasks.model import Plan, PlanStep

        fallback = self._deterministic_plan_for_intent(classified, semantic_plan)
        steps = []
        previous_step_id = ""
        for raw in fallback.steps:
            tool_id = raw.action
            if raw.action == "route_subsystems" and semantic_plan.audience in {"vp", "cfo"}:
                pass
            step = PlanStep(
                step_id=raw.step_id,
                description=raw.success_criteria or raw.action.replace("_", " "),
                tool_id=tool_id,
                args=dict(raw.args),
                depends_on=[previous_step_id] if previous_step_id else [],
                success_criteria=raw.success_criteria or "step completed",
            )
            steps.append(step)
            previous_step_id = raw.step_id
            if raw.action == "verify_results" and semantic_plan.audience in {"vp", "cfo"}:
                context_step_id = f"{raw.step_id}_pack"
                steps.append(
                    PlanStep(
                        step_id=context_step_id,
                        description="Build role-aware context pack",
                        tool_id="build_context_pack",
                        depends_on=[raw.step_id],
                        success_criteria="Context pack returned",
                    )
                )
                previous_step_id = context_step_id
        return Plan(
            goal=classified.intent.value,
            steps=steps,
            max_iterations=1,
        )

    @staticmethod
    def _normalize_shared_plan(plan, fallback):
        usable_steps = [
            step for step in getattr(plan, "steps", []) if getattr(step, "tool_id", None)
        ]
        if not usable_steps:
            return fallback
        if not any((step.tool_id or "") == "retrieve_context" for step in plan.steps):
            return fallback
        if not any((step.tool_id or "") == "synthesize" for step in plan.steps):
            return fallback
        fallback_ids = {step.tool_id or "" for step in getattr(fallback, "steps", [])}
        plan_ids = {step.tool_id or "" for step in getattr(plan, "steps", [])}
        required_ids = {
            tool_id
            for tool_id in ("execute_sql", "analyze_results", "verify_results")
            if tool_id in fallback_ids
        }
        if not required_ids.issubset(plan_ids):
            return fallback
        return plan

    def _execute_agentic_plan(
        self,
        *,
        question: str,
        run_id: str,
        session_id: str,
        classified: ClassifiedIntent,
        semantic_plan: SemanticAnalysisPlan,
        plan: AgenticPlan,
        kernel_ctx: RunContext,
        agentic_enabled: bool,
        provider: Any | None,
    ) -> dict[str, Any]:
        context = self._empty_context(question, classified.intent.value)
        subsystem_hints: list[str] = []
        sql_result: dict[str, Any] | None = None
        data_profile: dict[str, Any] | None = None
        workflow_summary: dict[str, Any] | None = None
        workflow_id: str | None = classified.workflow_id
        assumptions: list[str] = []
        corrections: list[dict[str, Any]] = []
        analysis_artifacts: dict[str, Any] = {}
        verification_checks: list[dict[str, Any]] = []
        packaging_profile: dict[str, Any] = {}
        step_artifacts: list[dict[str, Any]] = []
        plan_steps: list[str] = []
        answer_text = ""
        synthesis_meta: dict[str, Any] = {}

        current_plan = plan
        max_iters = plan.max_iterations if agentic_enabled else 1
        iterations = 1

        for i in range(1, max_iters + 1):
            iterations = i
            failed_steps: list[str] = []
            plan_steps.append(f"iteration {i}")

            for step in current_plan.steps:
                started = time.perf_counter()
                artifact = {
                    "step_id": step.step_id,
                    "action": step.action,
                    "ok": True,
                    "error": None,
                    "summary": "",
                }
                try:
                    if step.action == "resolve_semantics":
                        artifact["summary"] = (
                            f"{semantic_plan.analysis_type} metrics={semantic_plan.metrics[:2]} "
                            f"sources={semantic_plan.candidate_sources[:2]}"
                        )

                    elif step.action == "retrieve_context":
                        context = self._fetch_context(question, classified, semantic_plan)
                        artifact["summary"] = f"retrieved {len(context.items)} context items"

                    elif step.action == "route_subsystems":
                        subsystem_hints = self._get_subsystem_hints(question, semantic_plan)
                        artifact["summary"] = f"subsystems={len(subsystem_hints)}"

                    elif step.action == "inspect_data":
                        data_profile = self._inspect_candidate_sources(
                            step.args,
                            semantic_plan,
                            kernel_ctx,
                        )
                        inspected = (data_profile or {}).get("inspections", [])
                        artifact["summary"] = f"inspected={len(inspected)} sources"

                    elif step.action == "execute_sql":
                        sql_result = self._execute_sql_step(
                            question,
                            step.args,
                            kernel_ctx,
                            semantic_plan=semantic_plan,
                            data_profile=data_profile,
                        )
                        assumptions.extend(sql_result.get("assumptions", []))
                        corrections.extend(sql_result.get("corrections", []))
                        artifact["summary"] = (
                            f"rows={len(sql_result.get('rows', []))}"
                            if not sql_result.get("error")
                            else f"error={sql_result.get('error')}"
                        )
                        if sql_result.get("error"):
                            artifact["ok"] = False
                            artifact["error"] = str(sql_result.get("error"))
                            failed_steps.append(step.step_id)

                    elif step.action == "analyze_results":
                        analysis_artifacts = self._analyze_sql_result(
                            question=question,
                            semantic_plan=semantic_plan,
                            sql_result=sql_result,
                        )
                        artifact["summary"] = (
                            f"analysis={analysis_artifacts.get('summary_type', 'none')}"
                            if analysis_artifacts
                            else "analysis=none"
                        )

                    elif step.action == "verify_results":
                        verification_checks = self._verify_sql_result(
                            question=question,
                            semantic_plan=semantic_plan,
                            sql_result=sql_result,
                            data_profile=data_profile,
                            kernel_ctx=kernel_ctx,
                        )
                        artifact["summary"] = f"checks={len(verification_checks)}"

                    elif step.action == "run_workflow":
                        requested_id = (
                            str(step.args.get("workflow_id") or workflow_id or "").strip() or None
                        )
                        workflow_summary, workflow_id = self._run_workflow(
                            question,
                            requested_id,
                            session_id,
                        )
                        if workflow_summary and not workflow_summary.get("error"):
                            wf_steps = workflow_summary.get("steps") or {}
                            sql_result = {
                                "columns": ["step", "status"],
                                "rows": [[k, str(v)[:200]] for k, v in wf_steps.items()],
                                "anomalies": [],
                                "note": f"Workflow '{workflow_id}' completed",
                            }
                            artifact["summary"] = f"workflow '{workflow_id}' completed"
                        else:
                            artifact["ok"] = False
                            artifact["error"] = str(
                                (workflow_summary or {}).get("error") or "workflow failed"
                            )
                            artifact["summary"] = artifact["error"]
                            failed_steps.append(step.step_id)

                    elif step.action == "synthesize":
                        _t0 = time.perf_counter()
                        packaging_profile = self._derive_packaging_profile(
                            semantic_plan=semantic_plan,
                            verification_checks=verification_checks,
                        )
                        answer_text, synthesis_meta = self._synthesize(
                            question,
                            context,
                            sql_result,
                            subsystem_hints,
                            run_id=run_id,
                            semantic_plan=semantic_plan,
                            analysis_artifacts=analysis_artifacts,
                            verification_checks=verification_checks,
                            packaging_profile=packaging_profile,
                        )
                        kernel_ctx.budget.add_latency((time.perf_counter() - _t0) * 1000)
                        artifact["summary"] = "answer synthesized"

                    else:
                        artifact["ok"] = False
                        artifact["error"] = f"unknown action: {step.action}"
                        artifact["summary"] = artifact["error"]
                        failed_steps.append(step.step_id)

                except Exception as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
                    artifact["ok"] = False
                    artifact["error"] = str(exc)
                    artifact["summary"] = f"failed: {exc}"
                    failed_steps.append(step.step_id)

                artifact["latency_ms"] = round((time.perf_counter() - started) * 1000, 2)
                step_artifacts.append(artifact)
                plan_steps.append(
                    f"{step.step_id}:{step.action}:{'ok' if artifact['ok'] else 'failed'}"
                )

            # Optional one-step repair/retry when failures happened and LLM is available.
            if not failed_steps or not agentic_enabled or provider is None or i >= max_iters:
                break

            repaired = self._repair_agentic_plan(
                provider=provider,
                question=question,
                failed_steps=failed_steps,
                classified=classified,
            )
            if repaired is None:
                break
            plan_steps.append(f"repair planner={repaired.planner} steps={len(repaired.steps)}")
            current_plan = repaired

        if not answer_text:
            _t0 = time.perf_counter()
            packaging_profile = self._derive_packaging_profile(
                semantic_plan=semantic_plan,
                verification_checks=verification_checks,
            )
            answer_text, synthesis_meta = self._synthesize(
                question,
                context,
                sql_result,
                subsystem_hints,
                run_id=run_id,
                semantic_plan=semantic_plan,
                analysis_artifacts=analysis_artifacts,
                verification_checks=verification_checks,
                packaging_profile=packaging_profile,
            )
            kernel_ctx.budget.add_latency((time.perf_counter() - _t0) * 1000)

        return {
            "context": context,
            "subsystem_hints": subsystem_hints,
            "sql_result": sql_result,
            "workflow_summary": workflow_summary,
            "workflow_id": workflow_id,
            "assumptions": assumptions,
            "corrections": corrections,
            "analysis_artifacts": analysis_artifacts,
            "verification_checks": verification_checks,
            "packaging_profile": packaging_profile,
            "answer": answer_text,
            "synthesis_meta": synthesis_meta,
            "step_artifacts": step_artifacts,
            "plan_steps": plan_steps,
            "iterations": iterations,
        }

    def _repair_agentic_plan(
        self,
        *,
        provider: Any,
        question: str,
        failed_steps: list[str],
        classified: ClassifiedIntent,
    ) -> AgenticPlan | None:
        try:
            runtime = generate_with_prompt(
                provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="data_agent.agentic_repair",
                variables={
                    "question": question,
                    "intent": classified.intent.value,
                    "failed_steps_json": json.dumps(failed_steps),
                },
                tools=[],
                tool_choice="none",
                request_text=question,
                context_text=json.dumps({"failed_steps": failed_steps}),
                callsite="data_agent.agentic_repair",
                event_log=self.event_log,
            )
            text = runtime.result.text
            repaired = self._parse_agentic_plan(text or "")
            if repaired is None:
                return None
            return AgenticPlan(steps=repaired.steps[:2], max_iterations=1, planner="llm-repair")
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return None

    def _execute_sql_step(
        self,
        question: str,
        args: dict[str, Any],
        kernel_ctx: RunContext | None = None,
        *,
        semantic_plan: SemanticAnalysisPlan,
        data_profile: dict[str, Any] | None,
    ) -> dict[str, Any]:
        sql = str(args.get("sql") or "").strip()
        if sql:
            guard = self._guard_instance()
            return guard.execute_query(sql=sql, run_ctx=kernel_ctx)

        source = str(args.get("source") or "").strip()
        if source:
            guard = self._guard_instance()
            inspection = guard.inspect_data(source=source, run_ctx=kernel_ctx)
            return {
                "columns": ["info"],
                "rows": [[inspection.get("summary", "schema inspection")]],
                "anomalies": [],
                "note": f"Inspection completed for source '{source}'",
            }
        return self._execute_sql_for_question(
            question,
            kernel_ctx,
            semantic_plan=semantic_plan,
            data_profile=data_profile,
        )

    def _inspect_candidate_sources(
        self,
        args: dict[str, Any],
        semantic_plan: SemanticAnalysisPlan,
        kernel_ctx: RunContext | None = None,
    ) -> dict[str, Any]:
        guard = self._guard_instance()
        requested = str(args.get("source") or "").strip()
        sources = [requested] if requested else list(semantic_plan.candidate_sources[:2])
        inspections: list[dict[str, Any]] = []
        for source in sources:
            if not source:
                continue
            inspection = guard.inspect_data(source=source, run_ctx=kernel_ctx)
            if inspection.get("status") == "ok":
                inspections.append(inspection)
        return {"inspections": inspections, "source_count": len(inspections)}

    def _empty_context(self, question: str, intent: str) -> ContextPyramidResult:
        from brain.context.models import ContextPyramidResult as CP

        query = RetrievalQuery(query=question, intent=intent)
        return CP(
            query=query,
            items=[],
            used_tokens=0,
            token_budget=self.token_budget,
            debug={"empty": True},
        )

    def _extract_json(self, text: str) -> Any:
        if not text:
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            start = text.find("{")
            end = text.rfind("}") + 1
            if start >= 0 and end > start:
                try:
                    return json.loads(text[start:end])
                except (
                    json.JSONDecodeError
                ):  # silent-ok: fail-soft, surface via metric/log elsewhere
                    return None
        return None

    def save_learning(
        self,
        content: str,
        *,
        category: str = "data_agent.correction",
        scope: str = "global",
        session_id: str | None = None,
    ) -> bool:
        """Persist a correction or learning to the memory system.

        Scope can be 'global' (shared across sessions) or 'personal' (session-bound).
        Returns True if saved successfully.

        Usage::

            result = agent.answer("...")
            if result.corrections:
                agent.save_learning(
                    f"For this query pattern: {result.corrections[0]}",
                    scope="global",
                )
        """
        try:
            self._store_learning_memory(
                content=content,
                category=f"{scope}.{category}",
                session_id=session_id or "cli",
                metadata={"scope": scope, "kind": category},
                importance=0.7,
            )
            return True
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return False

    def _store_learning_memory(
        self,
        *,
        content: str,
        category: str,
        session_id: str,
        metadata: dict[str, Any] | None = None,
        importance: float = 0.65,
    ) -> str:
        from brain.memory import LongTermMemory, MemoryStore, content_hash

        text = str(content or "").strip()
        if not text:
            raise ValueError("content is required")

        store = MemoryStore(self.db_path, event_log=self.event_log)
        stored = store.ltm_add(
            LongTermMemory(
                memory_id="",
                status="active",
                category=category,
                content=text,
                content_hash=content_hash(text),
                importance=importance,
                source_type="data_agent",
                source_episode_ids=[session_id],
                metadata=dict(metadata or {}),
            ),
            dedup=True,
        )
        try:
            store.ltm_reinforce(stored.memory_id, amount=0.03)
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            pass
        return stored.memory_id

    # ------------------------------------------------------------------
    # Context retrieval
    # ------------------------------------------------------------------

    def _fetch_context(
        self,
        question: str,
        classified: ClassifiedIntent,
        semantic_plan: SemanticAnalysisPlan,
    ) -> ContextPyramidResult:
        # Build the pipeline per-call so tests that override
        # `context_retriever` / `_hybrid_retriever` after init still take effect.
        pipeline = ContextPipeline(
            settings=self.settings,
            event_log=self.event_log,
            context_retriever=self.context_retriever,
            vector_store=self._vector_store,
            db_path=self.db_path,
            top_k=self.top_k,
            token_budget=self.token_budget,
            hybrid_retriever=self._hybrid_retriever,
        )
        return pipeline.fetch(question, classified, semantic_plan)

    def _get_subsystem_hints(
        self,
        question: str,
        semantic_plan: SemanticAnalysisPlan,
    ) -> list[str]:
        """Best-effort subsystem routing via CodifiedContextService."""
        try:
            from brain.context.codified_context import CodifiedContextService

            registry_path = self.settings.paths.state_dir.parent / "ops" / "context_registry.yaml"
            if not registry_path.exists():
                return []
            svc = CodifiedContextService(registry_path=registry_path)
            matches = svc.find_relevant_context(
                augment_question(question, semantic_plan),
                top_k=3,
            )
            return [
                f"{m.subsystem_id} (score={m.score:.1f}, keywords={m.matched_keywords[:3]})"
                for m in matches
            ]
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return []

    def _list_data_sources(self) -> list[str]:
        import sqlite3

        try:
            with sqlite3.connect(str(self.db_path)) as conn:
                rows = conn.execute(
                    """
                    SELECT name
                    FROM sqlite_master
                    WHERE type = 'table'
                      AND name NOT LIKE 'sqlite_%'
                    ORDER BY name
                    """
                ).fetchall()
            return [str(row[0]) for row in rows]
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return []

    def _search_memory_preferences(
        self,
        *,
        query: str,
        category: str,
        top_k: int = 5,
    ) -> list[str]:
        if self._memory_retriever is None:
            return []
        try:
            rows = self._memory_retriever.search(
                query,
                top_k=top_k,
                category=category,
                status="active",
            )
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return []
        return [str(row.content) for row in rows if getattr(row, "content", None)]

    def _apply_catalog_semantics(
        self,
        question: str,
        semantic_plan: SemanticAnalysisPlan,
    ) -> SemanticAnalysisPlan:
        catalog = self._semantic_catalog
        if not catalog.datasets:
            return semantic_plan

        matched_datasets = catalog.match_datasets(question)
        matched_metrics = catalog.match_metrics(question)
        candidate_sources = list(semantic_plan.candidate_sources)
        metrics = list(semantic_plan.metrics)
        rationale = list(semantic_plan.rationale)
        changed = False

        for metric in matched_metrics:
            metric_name = metric.metric_id.split(".", 1)[-1]
            if metric_name not in metrics and metric.metric_id not in metrics:
                metrics.append(metric_name)
                changed = True
            if metric.dataset_id and metric.dataset_id not in candidate_sources:
                candidate_sources.insert(0, metric.dataset_id)
                changed = True
            rationale.append(f"catalog_metric={metric.metric_id}")

        for dataset in matched_datasets:
            if dataset.dataset_id not in candidate_sources:
                candidate_sources.insert(0, dataset.dataset_id)
                changed = True
            rationale.append(f"catalog_dataset={dataset.dataset_id}")

        if len(candidate_sources) > 1:
            joins = catalog.joins_for_datasets(candidate_sources[:3])
            for join in joins[:2]:
                rationale.append(
                    f"catalog_join={join.left_dataset}.{join.left_key}->{join.right_dataset}.{join.right_key}"
                )

        if not changed and len(rationale) == len(semantic_plan.rationale):
            return semantic_plan

        deduped_sources: list[str] = []
        for source in candidate_sources:
            if source and source not in deduped_sources:
                deduped_sources.append(source)
        deduped_metrics: list[str] = []
        for metric in metrics:
            if metric and metric not in deduped_metrics:
                deduped_metrics.append(metric)

        return replace(
            semantic_plan,
            candidate_sources=deduped_sources[:4],
            metrics=deduped_metrics[:5],
            rationale=rationale[:10],
            confidence=min(0.99, round(semantic_plan.confidence + 0.03, 3)),
        )

    def _apply_learned_analysis_preferences(
        self,
        question: str,
        semantic_plan: SemanticAnalysisPlan,
    ) -> SemanticAnalysisPlan:
        query = " ".join(
            part
            for part in [
                question,
                semantic_plan.analysis_type,
                semantic_plan.audience,
                *semantic_plan.candidate_sources[:2],
            ]
            if part
        )
        memories = self._search_memory_preferences(
            query=query,
            category="personal.data_agent.analysis_pattern",
            top_k=3,
        )
        preferred_source = None
        for content in memories:
            preferred_source = self._parse_learning_field(content, "source")
            if preferred_source:
                break
        if not preferred_source:
            return semantic_plan

        candidate_sources = list(semantic_plan.candidate_sources)
        available_sources = set(self._list_data_sources())
        changed = False
        if (
            preferred_source in candidate_sources
            and candidate_sources
            and candidate_sources[0] != preferred_source
        ):
            candidate_sources = [preferred_source] + [
                s for s in candidate_sources if s != preferred_source
            ]
            changed = True
        elif not candidate_sources and preferred_source in available_sources:
            candidate_sources = [preferred_source]
            changed = True

        if not changed:
            return semantic_plan
        rationale = list(semantic_plan.rationale) + [
            f"preferred_source={preferred_source} from prior verified analyses"
        ]
        return replace(
            semantic_plan,
            candidate_sources=candidate_sources,
            rationale=rationale[:8],
            confidence=min(0.99, round(semantic_plan.confidence + 0.02, 3)),
        )

    @staticmethod
    def _parse_learning_field(content: str, field_name: str) -> str | None:
        import re

        match = re.search(rf"{field_name}=([a-zA-Z0-9_\-\.]+)", str(content or ""))
        if not match:
            return None
        return match.group(1)

    # ------------------------------------------------------------------
    # SQL path
    # ------------------------------------------------------------------

    def _guard_instance(self):
        if self._guard is None:
            from brain.agent.execution_guard import ExecutionGuard

            self._guard = ExecutionGuard(db_path=self.db_path, settings=self.settings)
        return self._guard

    def _tool_executor_instance(self):
        if self._tool_executor is None:
            from brain.kernel.tooling.executor import ToolExecutor
            from brain.kernel.tooling.permissions import ToolPolicy
            from brain.kernel.tooling.registry import get_default_registry

            self._tool_executor = ToolExecutor(
                registry=get_default_registry(),
                policy=ToolPolicy.normal(allowed_tools={"query.run"}),
                event_log=self.event_log,
            )
        return self._tool_executor

    def _action_executor_instance(self):
        if self._action_executor is None:
            from brain.kernel.tooling.executor import ToolExecutor
            from brain.kernel.tooling.permissions import ToolPolicy
            from brain.kernel.tooling.registry import get_default_registry

            self._action_executor = ToolExecutor(
                registry=get_default_registry(),
                policy=ToolPolicy.normal(
                    allowed_tools={"tasks.create", "vault.write", "decision.emit"}
                ),
                event_log=self.event_log,
            )
        return self._action_executor

    def _support_executor_instance(self):
        if self._support_executor is None:
            from brain.kernel.tooling.executor import ToolExecutor
            from brain.kernel.tooling.permissions import ToolPolicy
            from brain.kernel.tooling.registry import get_default_registry

            self._support_executor = ToolExecutor(
                registry=get_default_registry(),
                policy=ToolPolicy.normal(allowed_tools={"context_pack.build", "eval.run"}),
                event_log=self.event_log,
            )
        return self._support_executor

    def _execute_sql_for_question(
        self,
        question: str,
        kernel_ctx: RunContext | None = None,
        *,
        semantic_plan: SemanticAnalysisPlan,
        data_profile: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Extract or generate SQL for the question, then execute it."""
        import re

        guard = self._guard_instance()

        # Check if there's an embedded SQL block
        sql_match = re.search(r"```sql\s*(.*?)\s*```", question, re.DOTALL | re.IGNORECASE)
        if sql_match:
            sql = sql_match.group(1).strip()
            return guard.execute_query(sql=sql, run_ctx=kernel_ctx)

        generated_sql, generation_assumptions = self._generate_sql_from_semantics(
            question,
            semantic_plan,
            data_profile,
        )
        if generated_sql:
            result = None
            if self._should_use_governed_query(semantic_plan):
                result = self._execute_governed_query(
                    sql=generated_sql,
                    kernel_ctx=kernel_ctx,
                    semantic_plan=semantic_plan,
                    data_profile=data_profile,
                )
            if result is None:
                result = guard.execute_query(sql=generated_sql, run_ctx=kernel_ctx)
            assumptions = list(result.get("assumptions", []))
            assumptions.extend(generation_assumptions)
            result["assumptions"] = assumptions
            result["note"] = (
                "Generated SQL from semantic plan and inspected schema. "
                + (result.get("note", "") or "")
            ).strip()
            return result

        # No safe deterministic SQL — ask the LLM to generate a query from schema context.
        return self._llm_generate_and_execute_sql(
            question,
            guard,
            kernel_ctx,
            semantic_plan=semantic_plan,
            data_profile=data_profile,
        )

    def _should_use_governed_query(self, semantic_plan: SemanticAnalysisPlan) -> bool:
        return semantic_plan.analysis_type in {
            "lookup",
            "breakdown",
            "trend",
            "comparison",
            "cohort",
            "funnel",
            "experiment",
        }

    def _execute_governed_query(
        self,
        *,
        sql: str,
        kernel_ctx: RunContext | None,
        semantic_plan: SemanticAnalysisPlan,
        data_profile: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        sources = self._build_query_tool_sources(semantic_plan, data_profile)
        if not sources:
            return None

        try:
            tool_result = self._tool_executor_instance().execute(
                kernel_ctx
                or RunContext.create(
                    agent_name="data_agent",
                    intent=f"query.run:{semantic_plan.analysis_type}",
                    budget=RunBudget(max_tool_calls=1, max_prompt_tokens=0),
                ),
                tool_id="query.run",
                args={
                    "sql": sql,
                    "sources": sources,
                    "row_limit": max(10, min(int(semantic_plan.limit or 20), 100)),
                    "preview": False,
                },
            )
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return None

        if not tool_result.success:
            return None

        payload = dict(tool_result.data or {})
        columns = [str(column) for column in payload.get("columns") or []]
        rows = self._normalize_query_rows(columns, payload.get("rows") or [])
        return {
            "status": "ok",
            "sql": sql,
            "columns": columns,
            "rows": rows,
            "row_count": int(payload.get("row_count") or len(rows)),
            "chart": payload.get("chart"),
            "anomalies": [],
            "corrections": [],
            "assumptions": [
                "Executed analytical SQL via governed kernel tool 'query.run'.",
            ],
            "execution_path": "query.run",
            "note": (
                "Executed via governed kernel ToolExecutor over the shared DuckDB query runtime."
            ),
        }

    def _build_query_tool_sources(
        self,
        semantic_plan: SemanticAnalysisPlan,
        data_profile: dict[str, Any] | None,
    ) -> dict[str, str]:
        source_names: list[str] = []
        if data_profile and data_profile.get("inspections"):
            for item in data_profile["inspections"]:
                source = str((item or {}).get("source") or "").strip()
                if source and source not in source_names:
                    source_names.append(source)
        for source in semantic_plan.candidate_sources:
            clean = str(source or "").strip()
            if clean and clean not in source_names:
                source_names.append(clean)
        return {source: f"sqlite:{self.db_path}#{source}" for source in source_names[:3]}

    @staticmethod
    def _normalize_query_rows(columns: list[str], rows: list[Any]) -> list[dict[str, Any]]:
        normalized: list[dict[str, Any]] = []
        for row in rows:
            if isinstance(row, dict):
                normalized.append(row)
                continue
            if isinstance(row, (list, tuple)):
                normalized.append(
                    {columns[idx]: row[idx] for idx in range(min(len(columns), len(row)))}
                )
        return normalized

    def _generate_sql_from_semantics(
        self,
        question: str,
        semantic_plan: SemanticAnalysisPlan,
        data_profile: dict[str, Any] | None,
    ) -> tuple[str | None, list[str]]:
        inspections = list((data_profile or {}).get("inspections") or [])
        if not inspections and semantic_plan.candidate_sources:
            inspection = self._guard_instance().inspect_data(
                source=semantic_plan.candidate_sources[0]
            )
            if inspection.get("status") == "ok":
                inspections = [inspection]
        if not inspections:
            return None, []

        inspection = inspections[0]
        source = str(inspection.get("source") or "").strip()
        schema = inspection.get("schema") or []
        if not source or not isinstance(schema, list):
            return None, []

        columns = [str(col.get("name") or "") for col in schema if isinstance(col, dict)]
        if not columns:
            return None, []

        analysis_type = semantic_plan.analysis_type
        if analysis_type not in {
            "lookup",
            "breakdown",
            "trend",
            "comparison",
            "change_summary",
            "cohort",
            "funnel",
            "experiment",
        }:
            return None, []

        dimension_col = self._match_column(semantic_plan.dimensions, columns)
        time_col = self._match_column(
            [
                "ts",
                "created_at",
                "event_time",
                "timestamp",
                "occurred_at",
                "updated_at",
                "date",
                "day",
            ],
            columns,
        )
        metric_col = self._match_column(semantic_plan.metrics, columns)

        lower = question.lower()
        if "average" in lower or "avg" in lower:
            agg_expr = f"AVG({metric_col}) AS value" if metric_col else None
        elif (
            any(token in lower for token in ("sum", "total"))
            and metric_col
            and metric_col != "count"
        ):
            agg_expr = f"SUM({metric_col}) AS value"
        else:
            agg_expr = "COUNT(*) AS value"

        if agg_expr is None:
            return None, []

        where_clauses: list[str] = []
        assumptions: list[str] = [f"Selected source '{source}' from semantic candidates."]
        for policy_filter in self._semantic_catalog.default_filters(source):
            if policy_filter not in where_clauses:
                where_clauses.append(policy_filter)
                assumptions.append(
                    f"Applied catalog policy filter `{policy_filter}` for dataset `{source}`."
                )
        if semantic_plan.start_date and semantic_plan.end_date and time_col:
            where_clauses.append(
                f"date({time_col}) BETWEEN date('{semantic_plan.start_date}') AND date('{semantic_plan.end_date}')"  # noqa: E501
            )
            assumptions.append(
                f"Applied time filter on '{time_col}' for {semantic_plan.start_date} to {semantic_plan.end_date}."  # noqa: E501
            )
        elif semantic_plan.time_window and not time_col:
            assumptions.append(
                f"Time window '{semantic_plan.time_window}' requested but no obvious time column was found."  # noqa: E501
            )

        where_sql = f" WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        limit = max(1, min(int(semantic_plan.limit or 20), 100))

        if analysis_type == "change_summary":
            summary_limit = max(5, min(limit, 12))
            time_clause = None
            if semantic_plan.start_date and semantic_plan.end_date and time_col:
                time_clause = (
                    f"date({time_col}) BETWEEN "
                    f"date('{semantic_plan.start_date}') AND date('{semantic_plan.end_date}')"
                )
            weekly_where_parts: list[str] = []
            if time_clause is not None:
                weekly_where_parts.append(time_clause)
            weekly_where_parts.append("status = 'completed'")
            for clause in where_clauses:
                if clause in weekly_where_parts:
                    continue
                weekly_where_parts.append(clause)
            weekly_where_sql = " WHERE " + " AND ".join(weekly_where_parts)
            sql = (
                "WITH weekly AS ("
                f"SELECT event_type, actor, status, ts FROM {source}{weekly_where_sql}"
            )
            sql += (
                "), counts AS ("
                "SELECT 'event_type_count' AS section, event_type AS item, COUNT(*) AS value, "
                "MAX(ts) AS last_seen, NULL AS detail, 0 AS section_order, COUNT(*) AS value_sort "
                "FROM weekly GROUP BY event_type ORDER BY value DESC LIMIT "
                f"{summary_limit}"
                "), recent AS ("
                "SELECT 'recent_event' AS section, event_type AS item, NULL AS value, ts AS last_seen, "  # noqa: E501
                "actor || ' [' || status || ']' AS detail, 1 AS section_order, 0 AS value_sort "
                "FROM weekly ORDER BY ts DESC LIMIT 5"
                ") "
                "SELECT section, item, value, last_seen, detail FROM ("
                "SELECT section, item, value, last_seen, detail, section_order, value_sort FROM counts "  # noqa: E501
                "UNION ALL "
                "SELECT section, item, value, last_seen, detail, section_order, value_sort FROM recent"  # noqa: E501
                ") ORDER BY section_order ASC, value_sort DESC, last_seen DESC"
            )
            assumptions.append(
                "Summarized weekly change from completed runtime events by event type plus recent examples."  # noqa: E501
            )
            return sql, assumptions

        if analysis_type in {"trend", "cohort"}:
            if not time_col:
                return None, assumptions + ["Trend analysis requested but no time column matched."]
            sql = (
                f"SELECT date({time_col}) AS period, {agg_expr} "
                f"FROM {source}{where_sql} "
                f"GROUP BY 1 ORDER BY 1"
            )
            return sql, assumptions

        if analysis_type in {"breakdown", "comparison", "funnel", "experiment"}:
            if not dimension_col:
                return None, assumptions + [
                    "Breakdown requested but no matching dimension column was found."
                ]
            sql = (
                f"SELECT {dimension_col} AS dimension, {agg_expr} "
                f"FROM {source}{where_sql} "
                f"GROUP BY 1 ORDER BY value DESC LIMIT {limit}"
            )
            assumptions.append(f"Grouped results by '{dimension_col}'.")
            return sql, assumptions

        sql = f"SELECT {agg_expr} FROM {source}{where_sql}"
        return sql, assumptions

    def _match_column(self, candidates: list[str], columns: list[str]) -> str | None:
        normalized = {col.lower(): col for col in columns}
        for candidate in candidates:
            token = candidate.lower().replace(" ", "_")
            if token in normalized:
                return normalized[token]
            singular = token[:-1] if token.endswith("s") else token
            for col in columns:
                lower = col.lower()
                if token == lower or singular == lower:
                    return col
                if token in lower or singular in lower:
                    return col
        return None

    def _llm_generate_and_execute_sql(
        self,
        question: str,
        guard: Any,
        kernel_ctx: RunContext | None = None,
        *,
        semantic_plan: SemanticAnalysisPlan,
        data_profile: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Use the LLM to generate a SQL query from the question + schema."""
        import re

        from brain.data_agent.prompt import _temporal_context

        tables = list(semantic_plan.candidate_sources[:3])
        if data_profile and data_profile.get("inspections"):
            tables = [
                str(item.get("source"))
                for item in data_profile["inspections"]
                if item.get("source")
            ]
        if not tables:
            tables = [
                "events",
                "ingests",
                "actions",
                "answers",
                "chat_sessions",
                "chat_messages",
                "tool_calls",
            ]
        schema_parts: list[str] = []
        for table in tables:
            try:
                info = guard.inspect_data(
                    source=table, run_ctx=None
                )  # don't burn budget on inspection
                if info.get("status") != "ok":
                    continue
                cols = ", ".join(f"{c['name']} {c['type']}" for c in info.get("schema", []))
                schema_parts.append(f"  {table} ({info.get('rowcount', '?')} rows): {cols}")
            except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
                continue

        if not schema_parts:
            return {
                "columns": [],
                "rows": [],
                "anomalies": [],
                "error": "No queryable tables found.",
            }

        schema_block = "\n".join(schema_parts)
        temporal = _temporal_context()

        provider = self._get_provider()
        if provider is None:
            # Fall back to schema inspection if no LLM available.
            try:
                inspection = guard.inspect_data(source="events", run_ctx=kernel_ctx)
                return {
                    "columns": ["info"],
                    "rows": [[inspection.get("summary", "schema inspection")]],
                    "anomalies": [],
                    "note": "LLM unavailable for SQL generation — showed events table schema.",
                }
            except Exception as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
                return {"columns": [], "rows": [], "anomalies": [], "error": str(exc)}

        try:
            runtime = generate_with_prompt(
                provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="data_agent.sql.generate",
                variables={
                    "schema_block": schema_block,
                    "temporal": temporal,
                    "semantic_plan_json": json.dumps(semantic_plan.to_dict(), default=str),
                    "question": question,
                },
                tools=[],
                tool_choice="none",
                request_text=question,
                context_text=(
                    f"Available tables and columns:\n{schema_block}\n\n"
                    f"{temporal}\nSemantic plan: {json.dumps(semantic_plan.to_dict(), default=str)}"
                ),
                callsite="data_agent.sql.generate",
                event_log=self.event_log,
            )
            response = runtime.result
            reply = response.text if hasattr(response, "text") else str(response)
            sql_match = re.search(r"```sql\s*(.*?)\s*```", reply, re.DOTALL | re.IGNORECASE)
            if not sql_match:
                # Try bare SELECT
                sql_match = re.search(r"(SELECT\s.+?)(?:;|\Z)", reply, re.DOTALL | re.IGNORECASE)
            if not sql_match:
                return {
                    "columns": ["info"],
                    "rows": [["LLM did not return a valid SQL query."]],
                    "anomalies": [],
                    "note": f"LLM response: {reply[:300]}",
                }

            sql = sql_match.group(1).strip().rstrip(";")
            return guard.execute_query(sql=sql, run_ctx=kernel_ctx)
        except Exception as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return {
                "columns": [],
                "rows": [],
                "anomalies": [],
                "error": f"SQL generation failed: {exc}",
            }

    def _verify_sql_result(
        self,
        *,
        question: str,
        semantic_plan: SemanticAnalysisPlan,
        sql_result: dict[str, Any] | None,
        data_profile: dict[str, Any] | None,
        kernel_ctx: RunContext | None = None,
    ) -> list[dict[str, Any]]:
        checks = [check.to_dict() for check in semantic_plan.verification_checks]
        if sql_result is None:
            return checks

        if sql_result.get("error"):
            return [
                {
                    "name": "query_execution",
                    "status": "fail",
                    "detail": str(sql_result.get("error")),
                },
                *checks,
            ]

        results: list[dict[str, Any]] = []
        source = None
        primary_inspection: dict[str, Any] | None = None
        if data_profile and data_profile.get("inspections"):
            primary_inspection = data_profile["inspections"][0]
            source = str(primary_inspection.get("source") or "").strip() or None
        elif semantic_plan.candidate_sources:
            source = semantic_plan.candidate_sources[0]

        results.append(
            {
                "name": "source_match",
                "status": "pass" if source else "warn",
                "detail": f"resolved source={source}" if source else "no source resolved",
            }
        )

        anomalies = sql_result.get("anomalies") or []
        results.append(
            {
                "name": "anomaly_scan",
                "status": "warn" if anomalies else "pass",
                "detail": (
                    f"execution guard flagged {len(anomalies)} anomalies"
                    if anomalies
                    else (
                        "governed query.run executed without guard anomalies"
                        if sql_result.get("execution_path") == "query.run"
                        else "no anomalies detected"
                    )
                ),
            }
        )

        results.append(
            self._review_sample_size(
                semantic_plan=semantic_plan,
                sql_result=sql_result,
            )
        )

        metric_check = self._review_metric_column_match(
            semantic_plan=semantic_plan,
            inspection=primary_inspection,
        )
        if metric_check is not None:
            results.append(metric_check)

        alternate_source_check = self._review_alternate_sources(
            semantic_plan=semantic_plan,
            resolved_source=source,
            data_profile=data_profile,
        )
        if alternate_source_check is not None:
            results.append(alternate_source_check)

        freshness_check = self._review_freshness(
            semantic_plan=semantic_plan,
            source=source,
            inspection=primary_inspection,
            kernel_ctx=kernel_ctx,
        )
        if freshness_check is not None:
            results.append(freshness_check)

        rows = sql_result.get("rows") or []
        if (
            semantic_plan.analysis_type
            in {
                "breakdown",
                "trend",
                "comparison",
                "cohort",
                "funnel",
                "experiment",
            }
            and source
            and rows
        ):
            reconciliation = self._reconcile_aggregate_total(
                sql=str(sql_result.get("sql") or ""),
                source=source,
                rows=rows,
                kernel_ctx=kernel_ctx,
            )
            if reconciliation is not None:
                results.append(reconciliation)

        sql_text = str(sql_result.get("sql") or "")
        for policy in self._semantic_catalog.dataset_policies(source or ""):
            if policy.rule_type == "filter" and policy.required_filter:
                policy_status = (
                    "pass" if policy.required_filter.lower() in sql_text.lower() else "warn"
                )
                results.append(
                    {
                        "name": f"policy:{policy.policy_id}",
                        "status": policy_status,
                        "detail": policy.description,
                    }
                )
            elif policy.rule_type == "privacy":
                results.append(
                    {
                        "name": f"policy:{policy.policy_id}",
                        "status": "warn" if semantic_plan.audience in {"vp", "cfo"} else "pass",
                        "detail": policy.description,
                    }
                )

        return results

    def _review_sample_size(
        self,
        *,
        semantic_plan: SemanticAnalysisPlan,
        sql_result: dict[str, Any],
    ) -> dict[str, Any]:
        row_count = int(sql_result.get("row_count") or len(sql_result.get("rows") or []))
        minimum = 1
        if semantic_plan.analysis_type in {"trend", "cohort"}:
            minimum = 3
        elif semantic_plan.analysis_type in {"breakdown", "comparison", "funnel", "experiment"}:
            minimum = 2
        return {
            "name": "sample_size_review",
            "status": "pass" if row_count >= minimum else "warn",
            "detail": f"returned_rows={row_count}, expected_min_rows={minimum}",
        }

    def _review_metric_column_match(
        self,
        *,
        semantic_plan: SemanticAnalysisPlan,
        inspection: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        metric_candidates = [
            metric for metric in semantic_plan.metrics if metric not in {"count", "sum", "average"}
        ]
        if not metric_candidates:
            return None
        if not inspection:
            return {
                "name": "metric_column_match",
                "status": "warn",
                "detail": "no inspected schema available for metric validation",
            }
        schema = inspection.get("schema") or []
        columns = [
            str(col.get("name") or "")
            for col in schema
            if isinstance(col, dict) and col.get("name")
        ]
        matched: list[str] = []
        missing: list[str] = []
        for metric in metric_candidates:
            match = self._match_column([metric], columns)
            if match:
                matched.append(f"{metric}->{match}")
            else:
                missing.append(metric)
        return {
            "name": "metric_column_match",
            "status": "pass" if not missing else "warn",
            "detail": (
                f"matched={matched}" if not missing else f"matched={matched}; missing={missing}"
            ),
        }

    def _review_alternate_sources(
        self,
        *,
        semantic_plan: SemanticAnalysisPlan,
        resolved_source: str | None,
        data_profile: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        if len(semantic_plan.candidate_sources) <= 1:
            return None
        inspected_sources = [
            str(item.get("source") or "")
            for item in (data_profile or {}).get("inspections") or []
            if isinstance(item, dict) and item.get("source")
        ]
        alternates = [
            source for source in semantic_plan.candidate_sources if source != resolved_source
        ]
        return {
            "name": "alternate_source_review",
            "status": "pass" if alternates else "warn",
            "detail": (
                f"resolved={resolved_source}; alternates={alternates}; inspected={inspected_sources}"  # noqa: E501
            ),
        }

    def _review_freshness(
        self,
        *,
        semantic_plan: SemanticAnalysisPlan,
        source: str | None,
        inspection: dict[str, Any] | None,
        kernel_ctx: RunContext | None,
    ) -> dict[str, Any] | None:
        if not semantic_plan.time_window or not source or not inspection:
            return None
        schema = inspection.get("schema") or []
        columns = [
            str(col.get("name") or "")
            for col in schema
            if isinstance(col, dict) and col.get("name")
        ]
        time_col = self._match_column(
            [
                "ts",
                "created_at",
                "event_time",
                "timestamp",
                "occurred_at",
                "updated_at",
                "date",
                "day",
            ],
            columns,
        )
        if not time_col:
            return {
                "name": "freshness_review",
                "status": "warn",
                "detail": "no time column found for freshness validation",
            }

        guard = self._guard_instance()
        freshness_result = guard.execute_query(
            sql=f"SELECT MAX(date({time_col})) AS latest_date FROM {source}",
            run_ctx=kernel_ctx,
        )
        if freshness_result.get("error"):
            return {
                "name": "freshness_review",
                "status": "warn",
                "detail": f"freshness query failed: {freshness_result.get('error')}",
            }
        rows = freshness_result.get("rows") or []
        latest_date = ""
        if rows and isinstance(rows[0], dict):
            latest_date = str(rows[0].get("latest_date") or "")
        expected_end = semantic_plan.end_date or ""
        status = "pass"
        if expected_end and latest_date and latest_date < expected_end:
            status = "warn"
        return {
            "name": "freshness_review",
            "status": status,
            "detail": f"latest_date={latest_date or 'unknown'}, expected_end={expected_end or 'unknown'}",  # noqa: E501
        }

    def _reconcile_aggregate_total(
        self,
        *,
        sql: str,
        source: str,
        rows: list[Any],
        kernel_ctx: RunContext | None = None,
    ) -> dict[str, Any] | None:
        import re

        if not sql or "count(*) as value" not in sql.lower():
            return None

        match = re.search(
            rf"from\s+{re.escape(source)}(?P<where>\s+where\s+.*?)(?:group by|order by|limit|$)",
            sql,
            re.IGNORECASE | re.DOTALL,
        )
        where_sql = match.group("where").strip() if match else ""
        total_sql = f"SELECT COUNT(*) AS total FROM {source} {where_sql}".strip()

        guard = self._guard_instance()
        total_result = guard.execute_query(sql=total_sql, run_ctx=kernel_ctx)
        if total_result.get("error"):
            return {
                "name": "aggregate_reconciliation",
                "status": "warn",
                "detail": f"reconciliation query failed: {total_result.get('error')}",
            }

        total_rows = total_result.get("rows") or []
        if not total_rows or not isinstance(total_rows[0], dict):
            return None

        baseline = int(total_rows[0].get("total") or 0)
        grouped_total = 0
        for row in rows:
            if isinstance(row, dict):
                grouped_total += int(row.get("value") or 0)
        return {
            "name": "aggregate_reconciliation",
            "status": "pass" if grouped_total == baseline else "warn",
            "detail": f"grouped_total={grouped_total}, baseline_total={baseline}",
        }

    def _score_confidence(
        self,
        *,
        classified: ClassifiedIntent,
        semantic_plan: SemanticAnalysisPlan,
        context: ContextPyramidResult,
        sql_result: dict[str, Any] | None,
        verification_checks: list[dict[str, Any]],
    ) -> tuple[float, list[str]]:
        score = (classified.confidence * 0.35) + (semantic_plan.confidence * 0.65)
        reasons = [
            f"intent_confidence={classified.confidence:.0%}",
            f"semantic_confidence={semantic_plan.confidence:.0%}",
        ]

        if context.items:
            score += 0.05
            reasons.append(f"context_items={len(context.items)}")
        else:
            score -= 0.08
            reasons.append("no_context")

        if sql_result and not sql_result.get("error"):
            score += 0.06
            reasons.append(f"sql_rows={len(sql_result.get('rows', []))}")
        elif sql_result and sql_result.get("error"):
            score -= 0.15
            reasons.append("sql_error")

        if semantic_plan.ambiguity_flags:
            score -= min(0.18, 0.05 * len(semantic_plan.ambiguity_flags))
            reasons.append("ambiguity=" + ",".join(semantic_plan.ambiguity_flags[:3]))

        for check in verification_checks:
            status = str(check.get("status") or "").lower()
            if status == "pass":
                score += 0.03
            elif status == "warn":
                score -= 0.03
            elif status == "fail":
                score -= 0.08
            if check.get("name"):
                reasons.append(f"{check['name']}={status}")

        return max(0.05, min(0.99, round(score, 3))), reasons[:12]

    def _analyze_sql_result(
        self,
        *,
        question: str,
        semantic_plan: SemanticAnalysisPlan,
        sql_result: dict[str, Any] | None,
    ) -> dict[str, Any]:
        if not sql_result or sql_result.get("error"):
            return {}

        rows = [row for row in (sql_result.get("rows") or []) if isinstance(row, dict)]
        columns = [str(column) for column in (sql_result.get("columns") or [])]
        if not rows:
            return {}

        artifacts: dict[str, Any] = {}
        if semantic_plan.analysis_type in {"trend", "cohort"}:
            artifacts = self._analyze_trend_result(rows, columns, sql_result)
        elif semantic_plan.analysis_type in {"breakdown", "comparison", "funnel", "experiment"}:
            artifacts = self._analyze_breakdown_result(rows, columns, sql_result)
        elif semantic_plan.analysis_type == "lookup":
            artifacts = {
                "summary_type": "lookup",
                "row_count": len(rows),
                "columns": columns,
                "chart": sql_result.get("chart"),
            }
        if artifacts:
            artifacts["analysis_mode"] = semantic_plan.analysis_type
        if semantic_plan.needs_python:
            python_artifacts = self._run_python_analysis(
                question=question,
                semantic_plan=semantic_plan,
                sql_result=sql_result,
                base_artifacts=artifacts,
            )
            if python_artifacts:
                artifacts = {**artifacts, **python_artifacts}
        return artifacts

    def _analyze_trend_result(
        self,
        rows: list[dict[str, Any]],
        columns: list[str],
        sql_result: dict[str, Any],
    ) -> dict[str, Any]:
        period_key = "period" if "period" in rows[0] else (columns[0] if columns else None)
        value_key = "value" if "value" in rows[0] else self._first_numeric_key(rows[0])
        if not period_key or not value_key:
            return {
                "summary_type": "trend",
                "row_count": len(rows),
                "chart": sql_result.get("chart"),
            }

        ordered: list[dict[str, Any]] = []
        for row in rows:
            value = self._coerce_number(row.get(value_key))
            period = row.get(period_key)
            if value is None or period is None:
                continue
            ordered.append({"period": str(period), "value": value})
        if not ordered:
            return {
                "summary_type": "trend",
                "row_count": len(rows),
                "chart": sql_result.get("chart"),
            }

        first = ordered[0]
        last = ordered[-1]
        delta = last["value"] - first["value"]
        delta_pct = None
        if first["value"] != 0:
            delta_pct = round((delta / abs(first["value"])) * 100.0, 1)
        peak = max(ordered, key=lambda item: item["value"])
        trough = min(ordered, key=lambda item: item["value"])
        direction = "flat"
        if delta > 0:
            direction = "up"
        elif delta < 0:
            direction = "down"
        return {
            "summary_type": "trend",
            "row_count": len(ordered),
            "first_period": first["period"],
            "first_value": first["value"],
            "last_period": last["period"],
            "last_value": last["value"],
            "delta": round(delta, 3),
            "delta_pct": delta_pct,
            "direction": direction,
            "peak_period": peak["period"],
            "peak_value": peak["value"],
            "trough_period": trough["period"],
            "trough_value": trough["value"],
            "chart": sql_result.get("chart"),
        }

    def _analyze_breakdown_result(
        self,
        rows: list[dict[str, Any]],
        columns: list[str],
        sql_result: dict[str, Any],
    ) -> dict[str, Any]:
        dimension_key = "dimension" if "dimension" in rows[0] else (columns[0] if columns else None)
        value_key = "value" if "value" in rows[0] else self._first_numeric_key(rows[0])
        if not dimension_key or not value_key:
            return {
                "summary_type": "breakdown",
                "row_count": len(rows),
                "chart": sql_result.get("chart"),
            }

        normalized: list[dict[str, Any]] = []
        for row in rows:
            value = self._coerce_number(row.get(value_key))
            dimension = row.get(dimension_key)
            if value is None or dimension is None:
                continue
            normalized.append({"dimension": str(dimension), "value": value})
        if not normalized:
            return {
                "summary_type": "breakdown",
                "row_count": len(rows),
                "chart": sql_result.get("chart"),
            }

        total = sum(item["value"] for item in normalized)
        leader = normalized[0]
        runner_up = normalized[1] if len(normalized) > 1 else None
        leader_share = round((leader["value"] / total) * 100.0, 1) if total else None
        top3_share = (
            round((sum(item["value"] for item in normalized[:3]) / total) * 100.0, 1)
            if total
            else None
        )
        return {
            "summary_type": "breakdown",
            "row_count": len(normalized),
            "leader_dimension": leader["dimension"],
            "leader_value": leader["value"],
            "leader_share": leader_share,
            "runner_up_dimension": runner_up["dimension"] if runner_up else None,
            "runner_up_value": runner_up["value"] if runner_up else None,
            "top3_share": top3_share,
            "total_value": round(total, 3),
            "chart": sql_result.get("chart"),
        }

    def _run_python_analysis(
        self,
        *,
        question: str,
        semantic_plan: SemanticAnalysisPlan,
        sql_result: dict[str, Any],
        base_artifacts: dict[str, Any],
    ) -> dict[str, Any]:
        import json as _json
        import sys

        from brain.workflows.executor import SandboxedExecutor

        rows = [row for row in (sql_result.get("rows") or []) if isinstance(row, dict)]
        if not rows:
            return {}

        run_dir = (
            self.settings.paths.state_dir.parent
            / "out"
            / "data-agent"
            / "python-analysis"
            / uuid.uuid4().hex[:12]
        )
        run_dir.mkdir(parents=True, exist_ok=True)

        payload = {
            "question": question,
            "semantic_plan": semantic_plan.to_dict(),
            "sql_result": {
                "columns": [str(column) for column in (sql_result.get("columns") or [])],
                "rows": rows[:200],
            },
            "base_artifacts": dict(base_artifacts or {}),
        }
        input_path = run_dir / "input.json"
        output_path = run_dir / "output.json"
        script_path = run_dir / "analysis.py"
        input_path.write_text(_json.dumps(payload, ensure_ascii=True), encoding="utf-8")
        script_path.write_text(self._python_analysis_script(), encoding="utf-8")

        executor = SandboxedExecutor(
            allowed_cwd=run_dir,
            timeout_s=20,
            extra_denied=["curl ", "wget ", "http://", "https://"],
        )
        result = executor.execute(
            f"{sys.executable} {script_path.name}",
            cwd=run_dir,
            timeout_s=20,
        )
        if result.returncode != 0 or result.denied:
            detail = (result.stderr or result.stdout or "sandboxed python failed").strip()
            return {
                "python_analysis_status": "failed",
                "python_analysis_error": detail[:300],
            }
        if not output_path.exists():
            return {
                "python_analysis_status": "failed",
                "python_analysis_error": "python analysis did not write output.json",
            }

        try:
            raw = _json.loads(output_path.read_text(encoding="utf-8"))
        except Exception as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return {
                "python_analysis_status": "failed",
                "python_analysis_error": f"invalid python analysis output: {exc}",
            }
        if not isinstance(raw, dict):
            return {
                "python_analysis_status": "failed",
                "python_analysis_error": "python analysis output was not an object",
            }

        artifacts = dict(raw)
        artifacts["python_analysis_status"] = "completed"
        artifacts["python_analysis_engine"] = "sandboxed_python"
        artifacts["python_artifacts"] = [str(input_path), str(script_path), str(output_path)]
        return artifacts

    @staticmethod
    def _python_analysis_script() -> str:
        return """
import json
import math
from pathlib import Path


def to_number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.replace(",", ""))
        except ValueError:
            return None
    return None


def percentile(sorted_values, q):
    if not sorted_values:
        return None
    idx = max(0, min(len(sorted_values) - 1, int(round((len(sorted_values) - 1) * q))))
    return sorted_values[idx]


payload = json.loads(Path("input.json").read_text(encoding="utf-8"))
question = str(payload.get("question") or "").lower()
plan = payload.get("semantic_plan") or {}
sql_result = payload.get("sql_result") or {}
base = payload.get("base_artifacts") or {}
rows = [row for row in (sql_result.get("rows") or []) if isinstance(row, dict)]
columns = [str(column) for column in (sql_result.get("columns") or [])]
analysis_type = str(plan.get("analysis_type") or "")

result = {}

if analysis_type in {"trend", "cohort"}:
    period_key = "period" if rows and "period" in rows[0] else (columns[0] if columns else None)
    value_key = "value" if rows and "value" in rows[0] else None
    if value_key is None and rows:
        for key, value in rows[0].items():
            if to_number(value) is not None:
                value_key = str(key)
                break
    ordered = []
    for row in rows:
        if period_key is None or value_key is None:
            continue
        period = row.get(period_key)
        value = to_number(row.get(value_key))
        if period is None or value is None:
            continue
        ordered.append({"period": str(period), "value": value})
    values = [item["value"] for item in ordered]
    if values:
        mean_value = sum(values) / len(values)
        variance = sum((value - mean_value) ** 2 for value in values) / len(values)
        stdev_value = math.sqrt(variance)
        anomalies = []
        if stdev_value > 0:
            for item in ordered:
                z_score = (item["value"] - mean_value) / stdev_value
                if abs(z_score) >= 1.8:
                    anomalies.append(
                        {
                            "period": item["period"],
                            "value": round(item["value"], 3),
                            "z_score": round(z_score, 2),
                        }
                    )
        result.update(
            {
                "python_summary_type": "trend_python",
                "mean_value": round(mean_value, 3),
                "stdev_value": round(stdev_value, 3),
                "anomaly_points": anomalies[:5],
                "anomaly_count": len(anomalies),
            }
        )
        if analysis_type == "cohort" and len(values) >= 2 and values[0] != 0:
            retention_change_pct = ((values[-1] - values[0]) / abs(values[0])) * 100.0
            result["cohort_retention_change_pct"] = round(retention_change_pct, 1)
        if ("forecast" in question or "predict" in question) and len(values) >= 2:
            n = len(values)
            xs = list(range(n))
            sum_x = sum(xs)
            sum_y = sum(values)
            sum_xx = sum(x * x for x in xs)
            sum_xy = sum(x * y for x, y in zip(xs, values))
            denom = (n * sum_xx) - (sum_x * sum_x)
            if denom != 0:
                slope = ((n * sum_xy) - (sum_x * sum_y)) / denom
                intercept = (sum_y - (slope * sum_x)) / n
                next_index = n
                forecast_value = intercept + (slope * next_index)
                result["forecast_next_value"] = round(forecast_value, 3)
                result["forecast_basis"] = "simple_linear_regression"

elif analysis_type in {"breakdown", "comparison", "funnel", "experiment"}:
    dimension_key = "dimension" if rows and "dimension" in rows[0] else (columns[0] if columns else None)
    value_key = "value" if rows and "value" in rows[0] else None
    if value_key is None and rows:
        for key, value in rows[0].items():
            if to_number(value) is not None:
                value_key = str(key)
                break
    normalized = []
    for row in rows:
        if dimension_key is None or value_key is None:
            continue
        dimension = row.get(dimension_key)
        value = to_number(row.get(value_key))
        if dimension is None or value is None:
            continue
        normalized.append({"dimension": str(dimension), "value": value})
    values = [item["value"] for item in normalized]
    total = sum(values)
    if normalized and total > 0:
        sorted_values = sorted(values)
        p75 = percentile(sorted_values, 0.75)
        long_tail = [item["dimension"] for item in normalized if item["value"] <= (p75 or 0)]
        hhi = sum(((item["value"] / total) * 100.0) ** 2 for item in normalized)
        result.update(
            {
                "python_summary_type": "breakdown_python",
                "segment_count": len(normalized),
                "concentration_hhi": round(hhi, 1),
                "long_tail_segments": long_tail[:5],
            }
        )
        if analysis_type == "funnel" and len(normalized) >= 2:
            conversion_steps = []
            first_value = normalized[0]["value"] or 0.0
            prev_value = None
            largest_drop = None
            largest_drop_value = None
            for item in normalized:
                from_previous = None
                from_first = None
                if prev_value not in (None, 0):
                    from_previous = round((item["value"] / prev_value) * 100.0, 1)
                if first_value:
                    from_first = round((item["value"] / first_value) * 100.0, 1)
                if prev_value is not None:
                    drop_value = prev_value - item["value"]
                    if largest_drop_value is None or drop_value > largest_drop_value:
                        largest_drop_value = drop_value
                        largest_drop = item["dimension"]
                conversion_steps.append(
                    {
                        "step": item["dimension"],
                        "value": round(item["value"], 3),
                        "conversion_from_previous_pct": from_previous,
                        "conversion_from_first_pct": from_first,
                    }
                )
                prev_value = item["value"]
            result["funnel_steps"] = conversion_steps
            result["largest_drop_step"] = largest_drop
        if analysis_type == "experiment" and len(normalized) >= 2:
            ranked = sorted(normalized, key=lambda item: item["value"], reverse=True)
            winner = ranked[0]
            baseline = ranked[1]
            lift_pct = None
            if baseline["value"] != 0:
                lift_pct = round(
                    ((winner["value"] - baseline["value"]) / abs(baseline["value"])) * 100.0,
                    1,
                )
            result["experiment_winner"] = winner["dimension"]
            result["experiment_baseline"] = baseline["dimension"]
            result["experiment_lift_pct"] = lift_pct
        if "segment" in question or "segmentation" in question or analysis_type == "breakdown":
            head = []
            middle = []
            tail = []
            cumulative = 0.0
            for item in normalized:
                share = item["value"] / total
                cumulative += share
                if cumulative <= 0.6:
                    head.append(item["dimension"])
                elif cumulative <= 0.9:
                    middle.append(item["dimension"])
                else:
                    tail.append(item["dimension"])
            result["segment_bands"] = {"head": head, "middle": middle, "tail": tail}

else:
    numeric_values = []
    for row in rows:
        for value in row.values():
            coerced = to_number(value)
            if coerced is not None:
                numeric_values.append(coerced)
    if numeric_values:
        result.update(
            {
                "python_summary_type": "numeric_profile",
                "min_value": round(min(numeric_values), 3),
                "max_value": round(max(numeric_values), 3),
                "mean_value": round(sum(numeric_values) / len(numeric_values), 3),
            }
        )

Path("output.json").write_text(json.dumps(result, ensure_ascii=True), encoding="utf-8")
""".strip()  # noqa: E501

    @staticmethod
    def _coerce_number(value: Any) -> float | None:
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            try:
                return float(value.replace(",", ""))
            except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
                return None
        return None

    @staticmethod
    def _first_numeric_key(row: dict[str, Any]) -> str | None:
        for key, value in row.items():
            if isinstance(value, bool):
                continue
            if isinstance(value, (int, float)):
                return str(key)
            if isinstance(value, str):
                try:
                    float(value.replace(",", ""))
                except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
                    continue
                return str(key)
        return None

    def _derive_packaging_profile(
        self,
        *,
        semantic_plan: SemanticAnalysisPlan,
        verification_checks: list[dict[str, Any]],
        action_kind: str | None = None,
    ) -> dict[str, Any]:
        audience = semantic_plan.audience or "analyst"
        profile_name = {
            "analyst": "detailed_analysis",
            "pm": "product_summary",
            "vp": "executive_summary",
            "cfo": "financial_brief",
        }.get(audience, "detailed_analysis")
        privacy_warning = any(
            str(check.get("name") or "").startswith("policy:")
            and "privacy" in str(check.get("name") or "").lower()
            and str(check.get("status") or "").lower() != "pass"
            for check in verification_checks
        )
        preview_row_limit = {
            "analyst": 10,
            "pm": 6,
            "vp": 4,
            "cfo": 3,
        }.get(audience, 6)
        include_preview_rows = not (privacy_warning and audience in {"vp", "cfo"})
        include_sql_detail = audience == "analyst" or action_kind == "query"
        preferred_artifact = "query" if audience == "analyst" else "report"
        if privacy_warning and audience in {"vp", "cfo"}:
            preferred_artifact = "report"
        return {
            "audience": audience,
            "profile": profile_name,
            "privacy_mode": "restricted" if privacy_warning else "standard",
            "include_preview_rows": include_preview_rows,
            "preview_row_limit": preview_row_limit,
            "include_sql_detail": include_sql_detail,
            "include_next_actions": audience in {"vp", "cfo"},
            "preferred_artifact": preferred_artifact,
        }

    def _suggest_actions(
        self,
        *,
        question: str,
        semantic_plan: SemanticAnalysisPlan,
        sql_result: dict[str, Any] | None,
        analysis_artifacts: dict[str, Any],
        verification_checks: list[dict[str, Any]],
        packaging_profile: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        if not sql_result or sql_result.get("error"):
            return []
        if any(str(check.get("status") or "").lower() == "fail" for check in verification_checks):
            return []
        packaging_profile = packaging_profile or self._derive_packaging_profile(
            semantic_plan=semantic_plan,
            verification_checks=verification_checks,
        )
        suggestions = [
            {
                "kind": "query",
                "label": "Save query",
                "reason": "Persist the verified SQL, assumptions, and preview rows as a reusable query artifact.",  # noqa: E501
            },
            {
                "kind": "task",
                "label": "Create task",
                "reason": "Create a follow-up task tied to this analysis.",
            },
            {
                "kind": "report",
                "label": "Save report",
                "reason": "Persist this verified analysis as a markdown report in the vault.",
            },
        ]
        if self._should_suggest_monitor(semantic_plan, analysis_artifacts, verification_checks):
            suggestions.insert(
                0,
                {
                    "kind": "monitor",
                    "label": "Create monitor",
                    "reason": (
                        "Track this metric proactively and emit a governed decision record "
                        "for follow-up when conditions change."
                    ),
                },
            )
        preferred_actions = self._load_action_preferences(
            question=question,
            semantic_plan=semantic_plan,
        )
        if preferred_actions:
            order = {kind: idx for idx, kind in enumerate(preferred_actions)}
            suggestions.sort(key=lambda item: (order.get(item["kind"], 99), item["kind"]))
            for item in suggestions:
                if item["kind"] in order:
                    item["reason"] += " Learned from prior accepted actions."
        else:
            preferred_artifact = str(packaging_profile.get("preferred_artifact") or "").strip()
            if preferred_artifact:
                suggestions.sort(
                    key=lambda item: (
                        0 if item["kind"] == preferred_artifact else 1,
                        1
                        if item["kind"] == "query"
                        and packaging_profile.get("privacy_mode") == "restricted"
                        else 0,
                        item["kind"],
                    )
                )
        if packaging_profile.get("privacy_mode") == "restricted":
            for item in suggestions:
                if item["kind"] in {"report", "query"}:
                    item["reason"] += (
                        " Packaging will restrict raw preview rows for broader audiences."
                    )
        if semantic_plan.analysis_type == "change_summary" and not analysis_artifacts:
            suggestions.sort(key=lambda item: 0 if item["kind"] == "report" else 1)
        return suggestions

    @staticmethod
    def _should_suggest_monitor(
        semantic_plan: SemanticAnalysisPlan,
        analysis_artifacts: dict[str, Any],
        verification_checks: list[dict[str, Any]],
    ) -> bool:
        if any(str(check.get("status") or "").lower() == "fail" for check in verification_checks):
            return False
        if analysis_artifacts.get("anomaly_count"):
            return True
        if analysis_artifacts.get("forecast_next_value") is not None:
            return True
        if semantic_plan.analysis_type in {"change_summary", "funnel", "experiment"}:
            return True
        return False

    def _load_action_preferences(
        self,
        *,
        question: str,
        semantic_plan: SemanticAnalysisPlan,
    ) -> list[str]:
        query = " ".join(
            part
            for part in [
                question,
                semantic_plan.analysis_type,
                semantic_plan.audience,
                *semantic_plan.candidate_sources[:2],
            ]
            if part
        )
        memories = self._search_memory_preferences(
            query=query,
            category="personal.data_agent.action_preference",
            top_k=5,
        )
        ordered: list[str] = []
        for content in memories:
            action = self._parse_learning_field(content, "action")
            if action and action not in ordered:
                ordered.append(action)
        return ordered[:2]

    def _extract_action_requests(
        self,
        *,
        question: str,
        suggested_actions: list[dict[str, Any]],
    ) -> list[ActionRequest]:
        if not suggested_actions:
            return []
        lower = question.lower()
        requests: list[ActionRequest] = []
        if any(
            token in lower
            for token in ("save this report", "save report", "write report", "export report")
        ):
            requests.append(
                ActionRequest(
                    kind="report",
                    title=self._derive_action_title(question, kind="report"),
                    rationale="User explicitly requested a saved report.",
                )
            )
        if any(
            token in lower
            for token in ("save this query", "save query", "save sql", "export query", "export sql")
        ):
            requests.append(
                ActionRequest(
                    kind="query",
                    title=self._derive_action_title(question, kind="query"),
                    rationale="User explicitly requested a saved query artifact.",
                )
            )
        if any(
            token in lower
            for token in (
                "monitor this",
                "create monitor",
                "set monitor",
                "watch this metric",
                "set alert",
                "create alert",
            )
        ):
            requests.append(
                ActionRequest(
                    kind="monitor",
                    title=self._derive_action_title(question, kind="monitor"),
                    rationale="User explicitly requested proactive monitoring.",
                )
            )
        if any(
            token in lower for token in ("create task", "open task", "add task", "follow up task")
        ):
            requests.append(
                ActionRequest(
                    kind="task",
                    title=self._derive_action_title(question, kind="task"),
                    rationale="User explicitly requested a follow-up task.",
                )
            )
        return requests

    def _derive_action_title(self, question: str, *, kind: str) -> str:
        cleaned = " ".join(str(question or "").strip().split())
        for phrase in (
            "monitor this",
            "create monitor",
            "set monitor",
            "watch this metric",
            "set alert",
            "create alert",
            "save this query",
            "save query",
            "save sql",
            "export query",
            "export sql",
            "save this report",
            "save report",
            "write report",
            "export report",
            "create task",
            "open task",
            "add task",
            "follow up task",
        ):
            cleaned = cleaned.replace(phrase, "").replace(phrase.title(), "")
        cleaned = cleaned.strip(" ?.-")
        if not cleaned:
            cleaned = "analysis"
        if kind == "report":
            prefix = "Data agent report"
        elif kind == "query":
            prefix = "Data agent query"
        elif kind == "monitor":
            prefix = "Data agent monitor"
        else:
            prefix = "Follow up"
        return f"{prefix}: {cleaned[:80]}"

    def _execute_actions(
        self,
        *,
        action_requests: list[ActionRequest],
        kernel_ctx: RunContext,
        question: str,
        semantic_plan: SemanticAnalysisPlan,
        sql_result: dict[str, Any] | None,
        analysis_artifacts: dict[str, Any],
        verification_checks: list[dict[str, Any]],
        confidence: float,
        run_id: str,
    ) -> list[dict[str, Any]]:
        if not action_requests or not sql_result or sql_result.get("error"):
            return []

        results: list[dict[str, Any]] = []
        executor = self._action_executor_instance()
        for request in action_requests:
            if request.kind == "report":
                body, path = self._build_report_artifact(
                    question=question,
                    semantic_plan=semantic_plan,
                    sql_result=sql_result,
                    analysis_artifacts=analysis_artifacts,
                    verification_checks=verification_checks,
                    confidence=confidence,
                )
                tool_result = executor.execute(
                    kernel_ctx,
                    tool_id="vault.write",
                    args={
                        "operation": "write_markdown",
                        "path": path,
                        "body": body,
                        "overwrite": True,
                        "conflict_mode": "overwrite",
                    },
                )
                results.append(self._normalize_action_result(request, tool_result, run_id))
            elif request.kind == "query":
                body, path = self._build_query_artifact(
                    question=question,
                    semantic_plan=semantic_plan,
                    sql_result=sql_result,
                    analysis_artifacts=analysis_artifacts,
                    verification_checks=verification_checks,
                    confidence=confidence,
                )
                tool_result = executor.execute(
                    kernel_ctx,
                    tool_id="vault.write",
                    args={
                        "operation": "write_markdown",
                        "path": path,
                        "body": body,
                        "overwrite": True,
                        "conflict_mode": "overwrite",
                    },
                )
                results.append(self._normalize_action_result(request, tool_result, run_id))
            elif request.kind == "monitor":
                path = self._monitor_artifact_path(question=question, semantic_plan=semantic_plan)
                tool_result = executor.execute(
                    kernel_ctx,
                    tool_id="decision.emit",
                    args={
                        "title": request.title,
                        "summary": self._build_monitor_summary(
                            semantic_plan=semantic_plan,
                            analysis_artifacts=analysis_artifacts,
                        ),
                        "rationale": self._build_monitor_rationale(
                            question=question,
                            semantic_plan=semantic_plan,
                            analysis_artifacts=analysis_artifacts,
                            verification_checks=verification_checks,
                        ),
                        "confidence": max(0.4, min(confidence, 0.95)),
                        "evidence_refs": list((sql_result or {}).get("columns") or [])[:5],
                        "tags": [
                            "data-agent",
                            "monitor",
                            semantic_plan.analysis_type,
                            semantic_plan.audience,
                        ],
                        "owner": "data_agent",
                        "outcome_status": "DECIDED",
                        "decision_key": self._slugify(
                            f"data-agent-monitor-{semantic_plan.analysis_type}-{question}"
                        )[:80],
                        "mirror_to_vault": True,
                        "vault_path": path,
                        "run_id": run_id,
                    },
                )
                results.append(self._normalize_action_result(request, tool_result, run_id))
            elif request.kind == "task":
                description = self._build_task_description(
                    question=question,
                    semantic_plan=semantic_plan,
                    analysis_artifacts=analysis_artifacts,
                    verification_checks=verification_checks,
                    confidence=confidence,
                )
                tool_result = executor.execute(
                    kernel_ctx,
                    tool_id="tasks.create",
                    args={
                        "title": request.title,
                        "description": description,
                        "priority": "medium",
                        "labels": ["data-agent", semantic_plan.analysis_type],
                        "source": "data_agent",
                        "metadata": {"run_id": run_id, "question": question[:200]},
                    },
                )
                results.append(self._normalize_action_result(request, tool_result, run_id))
        return results

    def _build_report_artifact(
        self,
        *,
        question: str,
        semantic_plan: SemanticAnalysisPlan,
        sql_result: dict[str, Any],
        analysis_artifacts: dict[str, Any],
        verification_checks: list[dict[str, Any]],
        confidence: float,
    ) -> tuple[str, str]:
        slug = self._slugify(f"{semantic_plan.analysis_type}-{question}")[:80]
        path = f"reports/data-agent/{slug or 'analysis'}.md"
        packaging_profile = self._derive_packaging_profile(
            semantic_plan=semantic_plan,
            verification_checks=verification_checks,
            action_kind="report",
        )
        lines = [
            f"# Data Agent Report: {question.strip()}",
            "",
            f"- Analysis type: {semantic_plan.analysis_type}",
            f"- Audience: {semantic_plan.audience}",
            f"- Confidence: {confidence:.2f}",
            f"- Packaging profile: {packaging_profile.get('profile')}",
            f"- Privacy mode: {packaging_profile.get('privacy_mode')}",
            "",
            "## Summary",
        ]
        summary = self._render_analysis_summary(
            semantic_plan=semantic_plan,
            sql_result=sql_result,
            analysis_artifacts=analysis_artifacts,
            verification_checks=verification_checks,
        )
        if not summary and semantic_plan.analysis_type == "change_summary":
            summary = self._render_change_summary(
                semantic_plan=semantic_plan,
                sql_result=sql_result,
                verification_checks=verification_checks,
            )
        lines.append(summary or "No deterministic summary available.")
        lines.extend(
            [
                "",
                "## Verification",
            ]
        )
        for check in verification_checks:
            lines.append(
                f"- {check.get('name')}: {check.get('status')} ({check.get('detail', '')})"
            )
        lines.extend(
            [
                "",
                "## Data Preview",
            ]
        )
        if packaging_profile.get("include_preview_rows"):
            preview_limit = int(packaging_profile.get("preview_row_limit") or 5)
            for row in (sql_result.get("rows") or [])[:preview_limit]:
                lines.append(f"- {row}")
        else:
            lines.append("- Preview rows withheld due to restricted packaging mode.")
        return "\n".join(lines).strip() + "\n", path

    def _build_query_artifact(
        self,
        *,
        question: str,
        semantic_plan: SemanticAnalysisPlan,
        sql_result: dict[str, Any],
        analysis_artifacts: dict[str, Any],
        verification_checks: list[dict[str, Any]],
        confidence: float,
    ) -> tuple[str, str]:
        slug = self._slugify(f"{semantic_plan.analysis_type}-{question}")[:80]
        path = f"reports/data-agent/queries/{slug or 'analysis-query'}.md"
        packaging_profile = self._derive_packaging_profile(
            semantic_plan=semantic_plan,
            verification_checks=verification_checks,
            action_kind="query",
        )
        lines = [
            f"# Data Agent Query: {question.strip()}",
            "",
            f"- Analysis type: {semantic_plan.analysis_type}",
            f"- Audience: {semantic_plan.audience}",
            f"- Confidence: {confidence:.2f}",
            f"- Packaging profile: {packaging_profile.get('profile')}",
            f"- Privacy mode: {packaging_profile.get('privacy_mode')}",
            f"- Sources: {', '.join(semantic_plan.candidate_sources) if semantic_plan.candidate_sources else 'unknown'}",  # noqa: E501
            "",
            "## SQL",
            "```sql",
            str(sql_result.get("sql") or "").strip(),
            "```",
            "",
            "## Semantic Plan",
            f"- Metrics: {', '.join(semantic_plan.metrics) if semantic_plan.metrics else 'none'}",
            f"- Dimensions: {', '.join(semantic_plan.dimensions) if semantic_plan.dimensions else 'none'}",  # noqa: E501
            f"- Grain: {semantic_plan.grain or 'unspecified'}",
            f"- Time window: {semantic_plan.time_window or 'none'}",
        ]
        if analysis_artifacts:
            lines.extend(
                [
                    "",
                    "## Analysis",
                ]
            )
            for key, value in analysis_artifacts.items():
                lines.append(f"- {key}: {value}")
        if verification_checks:
            lines.extend(
                [
                    "",
                    "## Verification",
                ]
            )
            for check in verification_checks:
                lines.append(
                    f"- {check.get('name')}: {check.get('status')} ({check.get('detail', '')})"
                )
        lines.extend(
            [
                "",
                "## Data Preview",
            ]
        )
        if packaging_profile.get("include_preview_rows"):
            preview_limit = int(packaging_profile.get("preview_row_limit") or 5)
            for row in (sql_result.get("rows") or [])[:preview_limit]:
                lines.append(f"- {row}")
        else:
            lines.append("- Preview rows withheld due to restricted packaging mode.")
        return "\n".join(lines).strip() + "\n", path

    def _monitor_artifact_path(
        self,
        *,
        question: str,
        semantic_plan: SemanticAnalysisPlan,
    ) -> str:
        slug = self._slugify(f"{semantic_plan.analysis_type}-{question}")[:80]
        return f"reports/data-agent/monitors/{slug or 'analysis-monitor'}.md"

    def _build_monitor_summary(
        self,
        *,
        semantic_plan: SemanticAnalysisPlan,
        analysis_artifacts: dict[str, Any],
    ) -> str:
        summary = (
            f"Monitor {semantic_plan.analysis_type} for "
            f"{', '.join(semantic_plan.metrics) if semantic_plan.metrics else 'key metrics'}"
        )
        if analysis_artifacts.get("anomaly_count"):
            summary += (
                f"; current analysis detected {analysis_artifacts.get('anomaly_count')} anomalies"
            )
        elif analysis_artifacts.get("forecast_next_value") is not None:
            summary += (
                f"; latest forecast next value is {analysis_artifacts.get('forecast_next_value')}"
            )
        return summary

    def _build_monitor_rationale(
        self,
        *,
        question: str,
        semantic_plan: SemanticAnalysisPlan,
        analysis_artifacts: dict[str, Any],
        verification_checks: list[dict[str, Any]],
    ) -> str:
        lines = [
            f"Question: {question}",
            f"Analysis type: {semantic_plan.analysis_type}",
            f"Audience: {semantic_plan.audience}",
        ]
        if semantic_plan.candidate_sources:
            lines.append(f"Sources: {', '.join(semantic_plan.candidate_sources[:3])}")
        if analysis_artifacts:
            lines.append(f"Analysis artifacts: {analysis_artifacts}")
        if verification_checks:
            lines.append("Verification:")
            for check in verification_checks[:5]:
                lines.append(
                    f"- {check.get('name')}: {check.get('status')} ({check.get('detail', '')})"
                )
        return "\n".join(lines)

    def _build_task_description(
        self,
        *,
        question: str,
        semantic_plan: SemanticAnalysisPlan,
        analysis_artifacts: dict[str, Any],
        verification_checks: list[dict[str, Any]],
        confidence: float,
    ) -> str:
        lines = [
            f"Question: {question}",
            f"Analysis type: {semantic_plan.analysis_type}",
            f"Confidence: {confidence:.2f}",
        ]
        if analysis_artifacts:
            lines.append(f"Analysis artifacts: {analysis_artifacts}")
        if verification_checks:
            lines.append("Verification:")
            for check in verification_checks[:5]:
                lines.append(
                    f"- {check.get('name')}: {check.get('status')} ({check.get('detail', '')})"
                )
        return "\n".join(lines)

    @staticmethod
    def _normalize_action_result(
        request: ActionRequest,
        tool_result: Any,
        run_id: str,
    ) -> dict[str, Any]:
        if getattr(tool_result, "success", False):
            return {
                "kind": request.kind,
                "title": request.title,
                "status": "completed",
                "rationale": request.rationale,
                "result": dict(getattr(tool_result, "data", {}) or {}),
                "run_id": run_id,
            }
        return {
            "kind": request.kind,
            "title": request.title,
            "status": "failed",
            "rationale": request.rationale,
            "error": str(getattr(tool_result, "error_message", "action failed")),
            "run_id": run_id,
        }

    @staticmethod
    def _append_action_outcome(answer_text: str, action_results: list[dict[str, Any]]) -> str:
        lines = [answer_text.rstrip(), "", "Actions:"]
        for result in action_results:
            if result.get("status") == "completed":
                payload = result.get("result") or {}
                if result.get("kind") == "report":
                    lines.append(f"- Saved report to `{payload.get('path', 'vault')}`.")
                elif result.get("kind") == "query":
                    lines.append(f"- Saved query artifact to `{payload.get('path', 'vault')}`.")
                elif result.get("kind") == "monitor":
                    lines.append(
                        "- Created monitor decision "
                        f"`{payload.get('record_id', '')}`"
                        + (
                            f" with mirror `{payload.get('mirrored_path')}`."
                            if payload.get("mirrored_path")
                            else "."
                        )
                    )
                elif result.get("kind") == "task":
                    lines.append(f"- Created task `{payload.get('task_id', '')}`.")
            else:
                lines.append(
                    f"- {result.get('kind')} failed: {result.get('error', 'unknown error')}."
                )
        return "\n".join(lines)

    def _learn_from_outcomes(
        self,
        *,
        question: str,
        semantic_plan: SemanticAnalysisPlan,
        analysis_artifacts: dict[str, Any],
        verification_checks: list[dict[str, Any]],
        action_results: list[dict[str, Any]],
        run_id: str,
        confidence: float,
    ) -> None:
        if self._memory_retriever is None:
            return

        del analysis_artifacts

        primary_source = (
            semantic_plan.candidate_sources[0] if semantic_plan.candidate_sources else ""
        )
        if (
            primary_source
            and confidence >= 0.78
            and self._verification_is_clean(verification_checks)
        ):
            content = (
                "data_agent_analysis_pattern "
                f"analysis_type={semantic_plan.analysis_type} "
                f"source={primary_source} "
                f"audience={semantic_plan.audience}"
            )
            try:
                self._store_learning_memory(
                    content=content,
                    category="personal.data_agent.analysis_pattern",
                    session_id=run_id,
                    metadata={
                        "question": question[:200],
                        "analysis_type": semantic_plan.analysis_type,
                        "source": primary_source,
                        "audience": semantic_plan.audience,
                        "confidence": confidence,
                    },
                    importance=min(0.95, max(0.65, confidence)),
                )
            except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
                pass

        for result in action_results:
            if str(result.get("status") or "").lower() != "completed":
                continue
            action_kind = str(result.get("kind") or "").strip().lower()
            if not action_kind:
                continue

            content_parts = [
                "data_agent_action_preference",
                f"analysis_type={semantic_plan.analysis_type}",
                f"audience={semantic_plan.audience}",
                f"action={action_kind}",
            ]
            if primary_source:
                content_parts.insert(2, f"source={primary_source}")
            try:
                self._store_learning_memory(
                    content=" ".join(content_parts),
                    category="personal.data_agent.action_preference",
                    session_id=run_id,
                    metadata={
                        "question": question[:200],
                        "analysis_type": semantic_plan.analysis_type,
                        "source": primary_source,
                        "audience": semantic_plan.audience,
                        "action": action_kind,
                    },
                    importance=0.72,
                )
            except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
                pass

    @staticmethod
    def _verification_is_clean(verification_checks: list[dict[str, Any]]) -> bool:
        if not verification_checks:
            return False
        statuses = [str(check.get("status") or "").lower() for check in verification_checks]
        return bool(statuses) and all(status == "pass" for status in statuses)

    @staticmethod
    def _slugify(value: str) -> str:
        import re

        return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")

    # ------------------------------------------------------------------
    # Workflow path
    # ------------------------------------------------------------------

    def _run_workflow(
        self,
        question: str,
        workflow_id: str | None,
        session_id: str,
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Run a workflow by ID or auto-select one that matches the question."""
        try:
            from brain.agent.tools import AgentToolRegistry
            from brain.workflows import WorkflowRegistry, WorkflowRunner

            registry = WorkflowRegistry(settings=self.settings, db_path=self.db_path)

            if workflow_id is None:
                # Try to auto-select an enabled workflow by title/id keyword match
                for wf_row in registry.list_workflows():
                    title_words = set(wf_row.spec.title.lower().split())
                    q_words = set(question.lower().split())
                    if len(title_words & q_words) >= 2 or wf_row.spec.id in question.lower():
                        workflow_id = wf_row.spec.id
                        break

            if workflow_id is None:
                return None, None

            row = registry.get_workflow(workflow_id)
            if row is None:
                return {"error": f"Workflow '{workflow_id}' not found"}, workflow_id

            tools = AgentToolRegistry(settings=self.settings, event_log=self.event_log)
            runner = WorkflowRunner(
                settings=self.settings,
                event_log=self.event_log,
                tools=tools,
                context_retriever=self.context_retriever,
                db_path=self.db_path,
            )
            summary = runner.run(
                workflow=row.spec,
                inputs={},
                session_id=session_id,
                trace_id=f"{session_id}:data_agent:{workflow_id}",
            )
            return summary, workflow_id

        except Exception as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return {"error": str(exc)}, workflow_id

    # ------------------------------------------------------------------
    # LLM synthesis
    # ------------------------------------------------------------------

    def _synthesize(
        self,
        question: str,
        context: ContextPyramidResult,
        sql_result: dict[str, Any] | None,
        subsystem_hints: list[str],
        *,
        run_id: str = "",
        semantic_plan: SemanticAnalysisPlan,
        analysis_artifacts: dict[str, Any],
        verification_checks: list[dict[str, Any]],
        context_pack: dict[str, Any] | None = None,
        packaging_profile: dict[str, Any] | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """Synthesize a grounded answer via the configured LLM provider."""
        if (
            semantic_plan.analysis_type == "change_summary"
            and sql_result
            and not sql_result.get("error")
        ):
            deterministic = self._render_change_summary(
                semantic_plan=semantic_plan,
                sql_result=sql_result,
                verification_checks=verification_checks,
            )
            if deterministic:
                return deterministic, {"degraded": False, "degradation_reason": None}
        if (
            semantic_plan.analysis_type
            in {"trend", "breakdown", "comparison", "cohort", "funnel", "experiment"}
            and sql_result
            and not sql_result.get("error")
        ):
            deterministic = self._render_analysis_summary(
                semantic_plan=semantic_plan,
                sql_result=sql_result,
                analysis_artifacts=analysis_artifacts,
                verification_checks=verification_checks,
            )
            if deterministic:
                return deterministic, {"degraded": False, "degradation_reason": None}

        user_content = build_user_prompt(
            question=question,
            context=context,
            sql_result=sql_result,
            subsystem_hints=subsystem_hints,
            semantic_plan=semantic_plan.to_dict(),
            analysis_artifacts=analysis_artifacts,
            verification_checks=verification_checks,
            context_pack=context_pack,
            packaging_profile=packaging_profile,
        )

        try:
            provider_name = "unknown"
            provider = self._get_provider()
            if provider is None:
                raise RuntimeError("provider unavailable")
            provider_name = str(getattr(provider, "name", "unknown"))

            runtime = generate_with_prompt(
                provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="data_agent.answer.user",
                variables={
                    "subsystem_hints_section": "",
                    "context_section": "",
                    "semantic_section": "",
                    "sql_section": "",
                    "analysis_section": "",
                    "verification_section": "",
                    "context_pack_section": "",
                    "packaging_section": "",
                    "question": question,
                },
                override_messages=[
                    *get_system_messages(),
                    {"role": "user", "content": user_content},
                ],
                tools=[],
                tool_choice="none",
                request_text=question,
                context_text=user_content,
                callsite="data_agent.answer",
                session_id=run_id,
                trace_id=run_id,
                event_log=self.event_log,
            )
            result = runtime.result
            degraded = bool(
                result.degraded or str(getattr(provider, "name", "")).startswith("local:")
            )
            degradation_reason = result.degradation_reason
            if degraded and not degradation_reason:
                degradation_reason = "local_echo_provider"
            return (
                result.text or "(No response generated)",
                {
                    "degraded": degraded,
                    "degradation_reason": degradation_reason,
                    "provider_failures": list(result.provider_failures or []),
                    "partial": bool(getattr(result, "partial", False)),
                },
            )

        except Exception as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            # Graceful fallback: return a summary of retrieved context
            lines: list[str] = [f"[LLM unavailable: {exc}]", ""]
            if context.items:
                lines.append("Retrieved context items:")
                for item in context.items[:6]:
                    lines.append(f"- [{item.layer.value}] {item.title}")
                    snippet = item.body[:200].replace("\n", " ")
                    if snippet:
                        lines.append(f"  {snippet}")
            else:
                lines.append(f"No context available. {no_context_guidance()}")
            return (
                "\n".join(lines),
                {
                    "degraded": True,
                    "degradation_reason": "llm_unavailable",
                    "provider_failures": [
                        {
                            "provider": provider_name,
                            "error_type": type(exc).__name__,
                            "error": str(exc),
                        }
                    ],
                    "partial": False,
                },
            )

    def _render_change_summary(
        self,
        *,
        semantic_plan: SemanticAnalysisPlan,
        sql_result: dict[str, Any],
        verification_checks: list[dict[str, Any]],
    ) -> str:
        rows = sql_result.get("rows") or []
        if not rows:
            return ""

        count_rows = [
            row
            for row in rows
            if isinstance(row, dict) and str(row.get("section") or "") == "event_type_count"
        ]
        recent_rows = [
            row
            for row in rows
            if isinstance(row, dict) and str(row.get("section") or "") == "recent_event"
        ]
        if not count_rows:
            return ""

        start = semantic_plan.start_date or "?"
        end = semantic_plan.end_date or "?"
        lines = [
            f"Completed runtime activity from {start} to {end}:",
            "",
            "| Event Type | Count | Last Seen (UTC) |",
            "| --- | ---: | --- |",
        ]
        for row in count_rows[:10]:
            item = str(row.get("item") or "?")
            value = int(row.get("value") or 0)
            last_seen = str(row.get("last_seen") or "")
            lines.append(f"| {item} | {value:,} | {last_seen} |")

        top = count_rows[0]
        top_type = str(top.get("item") or "?")
        top_count = int(top.get("value") or 0)
        top_seen = str(top.get("last_seen") or "")

        lines.extend(
            [
                "",
                "Key observations:",
                f"- Highest-volume event type was `{top_type}` with {top_count:,} completed events; latest occurrence was {top_seen}.",  # noqa: E501
            ]
        )

        if len(count_rows) > 1:
            second = count_rows[1]
            lines.append(
                f"- Next highest was `{second.get('item')}` with {int(second.get('value') or 0):,} completed events."  # noqa: E501
            )

        active_recent = [
            row for row in count_rows if str(row.get("last_seen") or "").startswith(str(end))
        ]
        if active_recent:
            recent_names = ", ".join(str(row.get("item") or "?") for row in active_recent[:4])
            lines.append(f"- Activity still visible on {end}: {recent_names}.")

        if recent_rows:
            lines.append("- Most recent completed events:")
            for row in recent_rows[:5]:
                lines.append(
                    f"  - {row.get('last_seen')}: `{row.get('item')}` by {row.get('detail')}"
                )

        warnings = [
            check for check in verification_checks if str(check.get("status")).lower() != "pass"
        ]
        if warnings:
            lines.extend(
                [
                    "",
                    "Verification:",
                ]
            )
            for check in warnings[:3]:
                lines.append(
                    f"- {check.get('name')}: {check.get('status')} ({check.get('detail', '')})"
                )
        else:
            lines.extend(
                [
                    "",
                    "Verification:",
                    "- Source match and anomaly scan passed.",
                ]
            )

        return "\n".join(lines)

    def _render_analysis_summary(
        self,
        *,
        semantic_plan: SemanticAnalysisPlan,
        sql_result: dict[str, Any],
        analysis_artifacts: dict[str, Any],
        verification_checks: list[dict[str, Any]],
    ) -> str:
        if not analysis_artifacts:
            return ""

        audience = semantic_plan.audience
        chart = analysis_artifacts.get("chart") or sql_result.get("chart")
        warnings = [
            check
            for check in verification_checks
            if str(check.get("status") or "").lower() != "pass"
        ]
        lines: list[str] = []

        if (
            semantic_plan.analysis_type in {"trend", "cohort"}
            and analysis_artifacts.get("summary_type") == "trend"
        ):
            last_period = analysis_artifacts.get("last_period")
            last_value = analysis_artifacts.get("last_value")
            direction = analysis_artifacts.get("direction")
            delta = analysis_artifacts.get("delta")
            delta_pct = analysis_artifacts.get("delta_pct")
            peak_period = analysis_artifacts.get("peak_period")
            peak_value = analysis_artifacts.get("peak_value")

            if audience == "analyst":
                lines.append(
                    f"Trend moved {direction} from {analysis_artifacts.get('first_value')} to {last_value} "  # noqa: E501
                    f"across {analysis_artifacts.get('row_count')} periods."
                )
            elif audience == "pm":
                lines.append(
                    f"Latest period ({last_period}) closed at {last_value}; the series is trending {direction}."  # noqa: E501
                )
            elif audience == "vp":
                lines.append(
                    f"Headline trend is {direction}; latest value is {last_value} in {last_period}."
                )
            elif audience == "cfo":
                lines.append(
                    f"Latest reported value is {last_value} in {last_period}, with trend {direction} over the selected window."  # noqa: E501
                )
            else:
                lines.append(
                    f"Trend is {direction}; latest value is {last_value} in {last_period}."
                )

            if delta_pct is not None:
                lines.append(f"Net change: {delta:+.1f} ({delta_pct:+.1f}%).")
            elif delta is not None:
                lines.append(f"Net change: {delta:+.1f}.")
            if analysis_artifacts.get("anomaly_count"):
                lines.append(
                    f"Python analysis flagged {analysis_artifacts.get('anomaly_count')} anomalous periods."  # noqa: E501
                )
            if analysis_artifacts.get("forecast_next_value") is not None:
                lines.append(
                    f"Next-period forecast: {analysis_artifacts.get('forecast_next_value')} "
                    f"via {analysis_artifacts.get('forecast_basis', 'python model')}."
                )
            if analysis_artifacts.get("python_analysis_status") == "failed":
                lines.append(
                    f"Advanced Python analysis was unavailable: {analysis_artifacts.get('python_analysis_error', 'unknown error')}."  # noqa: E501
                )
            if analysis_artifacts.get("cohort_retention_change_pct") is not None:
                lines.append(
                    f"Cohort retention change across the window: {analysis_artifacts.get('cohort_retention_change_pct'):+.1f}%."  # noqa: E501
                )
            lines.append(f"Peak period: {peak_period} ({peak_value}).")
            lines.append(
                f"Lowest period: {analysis_artifacts.get('trough_period')} ({analysis_artifacts.get('trough_value')})."  # noqa: E501
            )
        elif (
            semantic_plan.analysis_type == "funnel"
            and analysis_artifacts.get("summary_type") == "breakdown"
        ):
            leader = analysis_artifacts.get("leader_dimension")
            leader_value = analysis_artifacts.get("leader_value")
            lines.append(f"Funnel starts with `{leader}` at {leader_value}.")
            if analysis_artifacts.get("largest_drop_step"):
                lines.append(
                    f"Largest drop is into `{analysis_artifacts.get('largest_drop_step')}`."
                )
            for step in (analysis_artifacts.get("funnel_steps") or [])[:4]:
                lines.append(
                    f"- {step.get('step')}: {step.get('value')} "
                    f"(from previous={step.get('conversion_from_previous_pct')}, "
                    f"from first={step.get('conversion_from_first_pct')})"
                )
        elif (
            semantic_plan.analysis_type == "experiment"
            and analysis_artifacts.get("summary_type") == "breakdown"
        ):
            leader = analysis_artifacts.get("leader_dimension")
            leader_value = analysis_artifacts.get("leader_value")
            lines.append(f"Leading variant is `{leader}` with {leader_value}.")
            if analysis_artifacts.get("experiment_lift_pct") is not None:
                lines.append(
                    f"Estimated lift vs `{analysis_artifacts.get('experiment_baseline')}`: "
                    f"{analysis_artifacts.get('experiment_lift_pct'):+.1f}%."
                )
            if analysis_artifacts.get("experiment_winner"):
                lines.append(
                    f"Python experiment winner: `{analysis_artifacts.get('experiment_winner')}`."
                )
        elif (
            semantic_plan.analysis_type in {"breakdown", "comparison"}
            and analysis_artifacts.get("summary_type") == "breakdown"
        ):
            leader = analysis_artifacts.get("leader_dimension")
            leader_value = analysis_artifacts.get("leader_value")
            leader_share = analysis_artifacts.get("leader_share")
            runner_up = analysis_artifacts.get("runner_up_dimension")
            runner_up_value = analysis_artifacts.get("runner_up_value")

            if audience == "analyst":
                lines.append(
                    f"Top segment is `{leader}` with {leader_value}; concentration is the main feature of this distribution."  # noqa: E501
                )
            elif audience == "pm":
                lines.append(f"`{leader}` is the leading segment with {leader_value}.")
            elif audience == "vp":
                lines.append(f"The distribution is led by `{leader}` at {leader_value}.")
            elif audience == "cfo":
                lines.append(f"`{leader}` contributes the largest share at {leader_value}.")
            else:
                lines.append(f"Top segment is `{leader}` with {leader_value}.")

            if leader_share is not None:
                lines.append(f"Leader share: {leader_share:.1f}% of the returned total.")
            if runner_up is not None:
                lines.append(f"Runner-up: `{runner_up}` with {runner_up_value}.")
            if analysis_artifacts.get("top3_share") is not None:
                lines.append(
                    f"Top 3 concentration: {analysis_artifacts.get('top3_share'):.1f}% of the returned total."  # noqa: E501
                )
            if analysis_artifacts.get("concentration_hhi") is not None:
                lines.append(
                    f"Python concentration score (HHI): {analysis_artifacts.get('concentration_hhi')}."  # noqa: E501
                )
            if analysis_artifacts.get("segment_bands"):
                bands = analysis_artifacts.get("segment_bands") or {}
                head = ", ".join(bands.get("head") or []) or "none"
                middle = ", ".join(bands.get("middle") or []) or "none"
                tail = ", ".join(bands.get("tail") or []) or "none"
                lines.append(f"Segment bands: head={head}; middle={middle}; tail={tail}.")
            if analysis_artifacts.get("long_tail_segments"):
                tail = ", ".join(analysis_artifacts.get("long_tail_segments") or [])
                lines.append(f"Long-tail segments: {tail}.")
            if analysis_artifacts.get("python_analysis_status") == "failed":
                lines.append(
                    f"Advanced Python analysis was unavailable: {analysis_artifacts.get('python_analysis_error', 'unknown error')}."  # noqa: E501
                )
        else:
            return ""

        if chart:
            lines.append(f"Suggested chart: {chart}.")

        if semantic_plan.audience in {"vp", "cfo"}:
            next_actions = []
            if analysis_artifacts.get("anomaly_count"):
                next_actions.append("create a monitor for anomaly follow-up")
            if analysis_artifacts.get("experiment_lift_pct") is not None:
                next_actions.append("validate the winning variant before broad rollout")
            if analysis_artifacts.get("largest_drop_step"):
                next_actions.append("investigate the largest funnel drop before scaling spend")
            if next_actions:
                lines.append("Recommended actions: " + "; ".join(next_actions[:2]) + ".")

        if warnings:
            lines.append("Verification warnings:")
            for check in warnings[:3]:
                lines.append(
                    f"- {check.get('name')}: {check.get('status')} ({check.get('detail', '')})"
                )
        else:
            lines.append("Verification: source match and consistency checks passed.")

        return "\n".join(lines)


__all__ = ["DataAgent", "DataAgentResult"]
