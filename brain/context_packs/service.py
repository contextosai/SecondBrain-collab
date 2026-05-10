"""Context pack service (v2 schema + persistence)."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from brain.config import get_settings
from brain.context import CodifiedContextService
from brain.decisions import DecisionCatalog
from brain.ingest import ArtifactStore, DistilledArtifactType, OpenLoopStatus
from brain.memory import MemoryPolicy, MemoryRetriever, MemoryStore, SourceEvidenceRetriever
from brain.retrieve import HybridRetriever
from brain.state import EventLog
from brain.db.topology import StateDatabase, resolve_db_path
from brain.tasks import TaskPlanner

from .schema_v2 import (
    ConflictItemV2,
    ContextPackV2,
    DecisionRef,
    DurableFactV2,
    EpisodeStateItem,
    RelevantFactV2,
    RoutingHints,
    TaskStepPlan,
)


class ContextPackService:
    """Build and persist Context Pack artifacts."""

    def __init__(
        self,
        db_path: Path,
        state_dir: Path,
        vault_path: Path,
        retriever: HybridRetriever,
        event_log: EventLog,
        token_budget: int = 800,
        codified_context: CodifiedContextService | None = None,
    ):
        self.db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)
        self.runtime_db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
        self.memory_db_path = resolve_db_path(db_path, StateDatabase.MEMORY)
        self.work_db_path = resolve_db_path(db_path, StateDatabase.WORK)
        self.state_dir = Path(state_dir)
        self.vault_path = Path(vault_path)
        self.retriever = retriever
        self.event_log = event_log
        self.token_budget = token_budget
        self.decision_catalog = DecisionCatalog(self.db_path)
        self.task_planner = TaskPlanner(self.work_db_path)
        self.artifact_store = ArtifactStore(self.db_path)
        self.memory_store = MemoryStore(self.memory_db_path, event_log=event_log)
        self.source_evidence_retriever = SourceEvidenceRetriever(
            self.memory_store,
            semantic_index=None,
            topk_semantic=0,
            topk_fts=20,
        )
        settings = get_settings()
        self.settings = settings
        self.memory_retriever = MemoryRetriever(
            self.memory_store,
            policy=MemoryPolicy(settings.memory),
            semantic_index=None,
            token_budget=max(200, token_budget),
            topk_semantic=12,
            topk_fts=20,
        )
        self.pack_dir = self.state_dir / "context_packs"
        self.pack_dir.mkdir(parents=True, exist_ok=True)
        self.codified_context = codified_context or self._build_codified_context()

    def build(
        self,
        intent: str,
        top_k: int,
        web_mode: Literal["off", "auto", "on"] = "off",
        persist: bool = True,
        include_plan: bool = True,
    ) -> ContextPackV2:
        durable_facts = self._durable_facts(intent, limit=max(6, top_k))
        decisions = self._decision_refs(intent, limit=5)
        open_loops = self._open_loops(limit=15)
        evidence = self._evidence(intent, limit=max(3, min(top_k, 6)))
        conflicts = self._conflicts(limit=5)
        compiler_intent = None
        if self.settings.context.prefer_promoted_knowledge:
            compiled = self._compiled_context(intent)
            if compiled is not None:
                compiler_contributed = bool(
                    compiled.selected_facts
                    or compiled.selected_workflows
                    or compiled.selected_decisions
                )
                if compiler_contributed:
                    compiler_intent = compiled.plan.intent.value
                durable_facts = self._merge_durable_facts(
                    durable_facts,
                    self._compiled_durable_facts(compiled),
                )
                decisions = self._merge_decisions(
                    decisions,
                    [
                        DecisionRef(
                            decision_id=str(item.get("decision_id", "")),
                            title=str(item.get("title", "")),
                            rationale=item.get("rationale"),
                            source_path=item.get("source_path"),
                        )
                        for item in compiled.selected_decisions
                    ],
                )
                open_loops = self._merge_open_loops(
                    open_loops,
                    [
                        f"{item.get('title', '')}: {item.get('body', '')}"
                        for item in compiled.selected_open_loops
                    ],
                )
                compiled_evidence = [
                    RelevantFactV2(
                        path=item.source_path,
                        anchor=item.anchor,
                        text=item.text,
                        score=item.score,
                        provenance="promoted_knowledge",
                    )
                    for item in compiled.supporting_evidence
                ]
                evidence = self._merge_relevant_facts(evidence, compiled_evidence)
                conflicts = self._merge_conflicts(
                    conflicts,
                    [
                        ConflictItemV2(
                            artifact_id=str(item.get("artifact_id", "")),
                            text=str(item.get("body") or item.get("title") or ""),
                            score=0.7,
                        )
                        for item in compiled.conflicts_detected
                    ],
                )
        facts = self._flatten_relevant_facts(durable_facts, evidence)
        episode_state = self._episode_state(limit=5)
        plan_steps: list[TaskStepPlan] = []
        if include_plan:
            plan_graph = self.task_planner.plan(intent)
            plan_steps = [
                TaskStepPlan(
                    step_id=s.step_id,
                    title=s.title,
                    dependencies=s.dependencies,
                    tool_requirements=s.tool_requirements,
                    risk_level=s.risk_level,
                )
                for s in plan_graph.steps
            ]
        routing_hints = self._routing_hints(intent)

        pack_id = self._pack_id(intent=intent, facts=facts, top_k=top_k, web_mode=web_mode)
        pack = ContextPackV2(
            pack_id=pack_id,
            intent=intent,
            constraints=[
                "memory_first_context_compilation",
                "raw_evidence_fallback_only",
                "cite_sources_for_nontrivial_claims",
            ],
            preferences=self._load_preferences(),
            durable_facts=durable_facts,
            relevant_facts=facts,
            prior_decisions=decisions,
            open_loops=open_loops,
            episode_state=episode_state,
            evidence=evidence,
            conflicts=conflicts,
            pack_strategy=(
                f"refined_context_compiler:{compiler_intent}" if compiler_intent else "memory_first"
            ),
            suggested_plan=plan_steps,
            allowed_actions=["read", "summarize", "plan", "ingest_with_confirmation"],
            success_criteria=[
                "grounded_in_compiled_memory",
                "contains_citations",
                "respects_guardrails",
            ],
            policy_controls={
                "default_mode": "read_only",
                "write_requires_confirmation": True,
                "web_mode": web_mode,
                "raw_evidence_fallback": True,
            },
            routing_hints=routing_hints,
            web_mode=web_mode,
        )
        dropped = pack.enforce_budget(self.token_budget)
        if dropped:
            self.event_log.log_event(
                event_type="context_pack.budget_trim",
                actor="context_pack_service",
                outputs={"dropped_facts": dropped, "token_budget": self.token_budget},
                status="completed",
            )
        self.event_log.log_event(
            event_type="context_pack.selection",
            actor="context_pack_service",
            inputs={"intent": intent, "pack_id": pack_id},
            outputs={
                "durable_fact_ids": [fact.memory_id for fact in durable_facts],
                "evidence_refs": [f"{fact.path}::{fact.anchor}" for fact in evidence],
                "open_loop_count": len(open_loops),
                "conflict_count": len(conflicts),
                "pack_strategy": pack.pack_strategy,
            },
            status="completed",
        )
        if persist:
            self.persist(pack)
        return pack

    def _compiled_context(self, intent: str):
        try:
            from brain.retrieval import ContextCompiler as RefinedContextCompiler

            compiler = RefinedContextCompiler(
                self.db_path,
                self.retriever,
                settings=self.settings.context,
            )
            return compiler.compile(intent)
        except Exception:
            return None

    def _durable_facts(self, intent: str, limit: int) -> list[DurableFactV2]:
        try:
            rows = self.memory_retriever.search(intent, top_k=limit, status="active")
        except Exception:
            rows = []
        out: list[DurableFactV2] = []
        for row in rows:
            mem = self.memory_store.ltm_get(row.memory_id)
            if mem is None:
                continue
            evidence_refs = []
            if isinstance(mem.metadata, dict):
                evidence_refs = [str(v) for v in mem.metadata.get("evidence_refs", [])]
            out.append(
                DurableFactV2(
                    memory_id=mem.memory_id,
                    category=mem.category,
                    text=mem.content,
                    score=row.score,
                    evidence_refs=evidence_refs,
                    provenance="memory_record",
                )
            )
        return out

    def _evidence(self, intent: str, limit: int) -> list[RelevantFactV2]:
        results = self.retriever.search(intent, top_k=limit)
        out = [
            RelevantFactV2(
                path=r.source_path,
                anchor=r.anchor,
                text=r.content,
                score=r.score,
                provenance="retrieval_hit",
            )
            for r in results
        ]
        try:
            evidence_rows = self.source_evidence_retriever.search(intent, top_k=limit)
        except Exception:
            evidence_rows = []
        for row in evidence_rows:
            out.append(
                RelevantFactV2(
                    path=row.source_ref,
                    anchor=row.anchor or row.evidence_id,
                    text=row.content,
                    score=row.score,
                    provenance="source_evidence",
                )
            )
        deduped: dict[tuple[str, str], RelevantFactV2] = {}
        for row in out:
            key = (row.anchor or row.path, row.text)
            existing = deduped.get(key)
            if existing is None or row.score > existing.score:
                deduped[key] = row
        return sorted(deduped.values(), key=lambda item: item.score, reverse=True)[:limit]

    @staticmethod
    def _merge_relevant_facts(
        left: list[RelevantFactV2],
        right: list[RelevantFactV2],
    ) -> list[RelevantFactV2]:
        deduped: dict[tuple[str, str], RelevantFactV2] = {}
        for row in [*left, *right]:
            key = (row.anchor or row.path, row.text)
            existing = deduped.get(key)
            if existing is None or row.score > existing.score:
                deduped[key] = row
        return sorted(deduped.values(), key=lambda item: item.score, reverse=True)

    @staticmethod
    def _flatten_relevant_facts(
        durable_facts: list[DurableFactV2], evidence: list[RelevantFactV2]
    ) -> list[RelevantFactV2]:
        merged: list[RelevantFactV2] = []
        for fact in durable_facts:
            merged.append(
                RelevantFactV2(
                    path=f"memory://{fact.memory_id}",
                    anchor=fact.category,
                    text=fact.text,
                    score=fact.score,
                    provenance="memory_record",
                )
            )
        merged.extend(evidence)
        return merged

    @staticmethod
    def _merge_durable_facts(
        current: list[DurableFactV2],
        incoming: list[DurableFactV2],
    ) -> list[DurableFactV2]:
        ordered: list[DurableFactV2] = []
        seen: set[str] = set()
        for fact in incoming + current:
            key = fact.memory_id or fact.text
            if key in seen:
                continue
            seen.add(key)
            ordered.append(fact)
        ordered.sort(key=lambda fact: fact.score, reverse=True)
        return ordered

    @staticmethod
    def _merge_decisions(
        current: list[DecisionRef],
        incoming: list[DecisionRef],
    ) -> list[DecisionRef]:
        ordered: list[DecisionRef] = []
        seen: set[str] = set()
        for item in incoming + current:
            key = item.decision_id or item.title
            if key in seen:
                continue
            seen.add(key)
            ordered.append(item)
        return ordered

    @staticmethod
    def _merge_open_loops(current: list[str], incoming: list[str]) -> list[str]:
        merged = []
        seen: set[str] = set()
        for item in incoming + current:
            if not item or item in seen:
                continue
            seen.add(item)
            merged.append(item)
        return merged

    @staticmethod
    def _merge_conflicts(
        current: list[ConflictItemV2],
        incoming: list[ConflictItemV2],
    ) -> list[ConflictItemV2]:
        merged: list[ConflictItemV2] = []
        seen: set[str] = set()
        for item in incoming + current:
            key = item.artifact_id or item.text
            if key in seen:
                continue
            seen.add(key)
            merged.append(item)
        return merged

    @staticmethod
    def _compiled_durable_facts(compiled) -> list[DurableFactV2]:
        out: list[DurableFactV2] = []
        for fact in compiled.selected_facts:
            out.append(
                DurableFactV2(
                    memory_id=fact.fact_id,
                    category="fact",
                    text=fact.canonical_text,
                    score=max(float(fact.confidence), float(fact.source_priority)),
                    evidence_refs=[str(fact.metadata_json.get("segment_id", ""))]
                    if isinstance(fact.metadata_json, dict)
                    else [],
                )
            )
        for workflow in compiled.selected_workflows:
            out.append(
                DurableFactV2(
                    memory_id=workflow.workflow_id,
                    category="workflow_asset",
                    text=workflow.steps_markdown or workflow.title,
                    score=float(workflow.confidence),
                    evidence_refs=[],
                )
            )
        return out

    def _open_loops(self, limit: int) -> list[str]:
        items = self.artifact_store.list_open_loops(status=OpenLoopStatus.OPEN, limit=limit)
        if items:
            return [f"{item.title}: {item.body}" for item in items]
        from brain.open_loops import scan_open_loops

        return [
            f"[{i['path']}:{i['line']}] {i['text']}"
            for i in scan_open_loops(self.vault_path, limit=limit)
        ]

    def _episode_state(self, limit: int) -> list[EpisodeStateItem]:
        episodes = self.memory_store.ep_list(limit=limit)
        out: list[EpisodeStateItem] = []
        for episode in episodes:
            if not episode.summary:
                continue
            out.append(
                EpisodeStateItem(
                    episode_id=episode.episode_id,
                    summary=episode.summary,
                    score=1.0,
                )
            )
        return out

    def _conflicts(self, limit: int) -> list[ConflictItemV2]:
        rows = self.artifact_store.list_artifacts(
            artifact_types=[DistilledArtifactType.CONFLICT],
            min_utility=0.0,
            limit=limit,
        )
        return [
            ConflictItemV2(
                artifact_id=row.artifact_id,
                text=row.body,
                score=max(row.utility_score, row.confidence),
            )
            for row in rows
        ]

    def persist(self, pack: ContextPackV2) -> Path:
        out_path = self.pack_dir / f"{pack.pack_id}.json"
        out_path.write_text(pack.to_json(indent=2), encoding="utf-8")
        self.event_log.log_event(
            event_type="context_pack.created",
            actor="agent",
            inputs={"intent": pack.intent, "pack_id": pack.pack_id},
            outputs={"path": str(out_path), "fact_count": len(pack.relevant_facts)},
            artifacts=[str(out_path)],
            status="completed",
        )
        return out_path

    def _decision_refs(self, intent: str, limit: int) -> list[DecisionRef]:
        tokens = {t.lower() for t in intent.split() if len(t) > 2}
        rows = self.decision_catalog.list(limit=100)
        scored = []
        for row in rows:
            hay = " ".join(
                [
                    row.get("title", ""),
                    row.get("rationale", "") or "",
                    row.get("source_path", ""),
                ]
            ).lower()
            score = sum(1 for t in tokens if t in hay)
            if score > 0:
                scored.append((score, row))
        scored.sort(key=lambda x: x[0], reverse=True)
        refs = []
        for _, row in scored[:limit]:
            refs.append(
                DecisionRef(
                    decision_id=row["decision_id"],
                    title=row["title"],
                    rationale=row.get("rationale"),
                    source_path=row.get("source_path"),
                )
            )
        return refs

    def _load_user_preferences(self) -> list[str]:
        candidates = [
            self.vault_path / "profile.md",
            self.vault_path / "user_profile.md",
            self.vault_path / "00_inbox" / "profile.md",
        ]
        prefs: list[str] = []
        for path in candidates:
            if not path.exists():
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    continue
                if line.startswith("- "):
                    prefs.append(line[2:].strip())
                elif line.lower().startswith("preference:"):
                    prefs.append(line.split(":", 1)[1].strip())
            if prefs:
                break
        return prefs[:12]

    def _load_preferences(self) -> list[str]:
        from brain.integrations.music.context import load_music_context_preferences

        return list(
            dict.fromkeys(
                [
                    *self._load_user_preferences(),
                    *load_music_context_preferences(self.runtime_db_path),
                ]
            )
        )

    def _pack_id(self, intent: str, facts: list[RelevantFactV2], top_k: int, web_mode: str) -> str:
        payload = json.dumps(
            {
                "intent": intent,
                "top_k": top_k,
                "web_mode": web_mode,
                "anchors": [f.anchor for f in facts],
                "date": datetime.now(timezone.utc).date().isoformat(),
            },
            sort_keys=True,
        )
        digest = hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]
        return f"cp_{digest}"

    def _build_codified_context(self) -> CodifiedContextService | None:
        try:
            settings = get_settings()
            if not settings.codified_context.enabled:
                return None
            return CodifiedContextService(
                registry_path=settings.codified_context.registry_path,
                retriever=self.retriever,
                workspace_root=Path.cwd(),
            )
        except Exception:
            return None

    def _routing_hints(self, intent: str) -> RoutingHints | None:
        if self.codified_context is None:
            return None

        matches = self.codified_context.find_relevant_context(intent, top_k=3)
        suggestion = self.codified_context.suggest_agent(intent, top_k=1)
        self.event_log.log_event(
            event_type="codified_context.lookup",
            actor="context_pack_service",
            inputs={"intent": intent},
            outputs={
                "matches": [m.model_dump(mode="json") for m in matches],
                "count": len(matches),
            },
            status="completed",
        )
        self.event_log.log_event(
            event_type="codified_context.agent_suggested",
            actor="context_pack_service",
            inputs={"intent": intent},
            outputs=suggestion.model_dump(mode="json"),
            status="completed",
        )
        if not matches:
            return RoutingHints(
                subsystems=[],
                suggested_agent=suggestion.agent_profile,
                confidence=suggestion.confidence,
                reason=suggestion.reason,
            )
        return RoutingHints(
            subsystems=[m.subsystem_id for m in matches],
            suggested_agent=suggestion.agent_profile,
            confidence=suggestion.confidence,
            reason=suggestion.reason,
        )
