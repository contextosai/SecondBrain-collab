"""Compile runtime context from promoted knowledge first and raw evidence second."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field

from brain.config import ContextSettings
from brain.decisions import DecisionCatalog
from brain.ingest import ArtifactStore, DistilledArtifactType, OpenLoopStatus
from brain.ingest.contract_validator import RefineryContractValidator
from brain.knowledge import FactRecord, FactRepository, WorkflowAsset, WorkflowRepository
from brain.retrieve import HybridRetriever

from .evidence_bundle import EvidenceBundle, EvidenceItem
from .query_planner import QueryPlan, QueryPlanner


class CompiledContext(BaseModel):
    query: str
    plan: QueryPlan
    selected_decisions: list[dict] = Field(default_factory=list)
    selected_facts: list[FactRecord] = Field(default_factory=list)
    selected_workflows: list[WorkflowAsset] = Field(default_factory=list)
    selected_open_loops: list[dict] = Field(default_factory=list)
    supporting_evidence: list[EvidenceItem] = Field(default_factory=list)
    conflicts_detected: list[dict] = Field(default_factory=list)
    omitted_due_to_budget: list[str] = Field(default_factory=list)
    summary_text: str = ""
    provenance_summary: list[str] = Field(default_factory=list)
    token_estimate: int = 0


class ContextCompiler:
    """Task-aware compiler that prefers promoted knowledge over raw chunks."""

    def __init__(
        self,
        db_path: Path,
        retriever: HybridRetriever,
        *,
        settings: ContextSettings,
    ) -> None:
        self.db_path = Path(db_path)
        self.retriever = retriever
        self.settings = settings
        self.planner = QueryPlanner()
        self.validator = RefineryContractValidator()
        self.fact_repo = FactRepository(self.db_path)
        self.workflow_repo = WorkflowRepository(self.db_path)
        self.decision_catalog = DecisionCatalog(self.db_path)
        self.artifact_store = ArtifactStore(self.db_path)

    def compile(self, query: str) -> CompiledContext:
        plan = self.planner.plan(query)
        facts = self._facts(query)
        workflows = self._workflows(query)
        decisions = self._decisions(query)
        open_loops = self._open_loops(query)
        evidence = self._evidence(query, need_backfill=not (facts or workflows or decisions))
        conflicts = self._conflicts()

        selected_facts: list[FactRecord] = []
        selected_workflows: list[WorkflowAsset] = []
        selected_decisions: list[dict] = []
        selected_open_loops: list[dict] = []
        supporting_evidence: list[EvidenceItem] = []
        omitted: list[str] = []
        total_tokens = 0

        for source_name in plan.retrieval_order:
            if source_name == "facts":
                total_tokens, omitted = self._append_items(
                    items=facts,
                    current_tokens=total_tokens,
                    target=selected_facts,
                    omitted=omitted,
                    label_attr="canonical_text",
                )
            elif source_name == "workflows":
                total_tokens, omitted = self._append_items(
                    items=workflows,
                    current_tokens=total_tokens,
                    target=selected_workflows,
                    omitted=omitted,
                    label_attr="title",
                )
            elif source_name == "decisions":
                total_tokens, omitted = self._append_items(
                    items=decisions,
                    current_tokens=total_tokens,
                    target=selected_decisions,
                    omitted=omitted,
                    label_attr="title",
                )
            elif source_name == "open_loops":
                total_tokens, omitted = self._append_items(
                    items=open_loops,
                    current_tokens=total_tokens,
                    target=selected_open_loops,
                    omitted=omitted,
                    label_attr="title",
                )
            elif source_name == "raw_evidence":
                total_tokens, omitted = self._append_items(
                    items=evidence.items,
                    current_tokens=total_tokens,
                    target=supporting_evidence,
                    omitted=omitted,
                    label_attr="source_path",
                )

        provenance = []
        if selected_facts:
            provenance.append(f"facts:{len(selected_facts)}")
        if selected_workflows:
            provenance.append(f"workflows:{len(selected_workflows)}")
        if selected_decisions:
            provenance.append(f"decisions:{len(selected_decisions)}")
        if selected_open_loops:
            provenance.append(f"open_loops:{len(selected_open_loops)}")
        if supporting_evidence:
            provenance.append(f"raw_evidence:{len(supporting_evidence)}")

        summary_parts = []
        if selected_facts:
            summary_parts.append(f"{len(selected_facts)} fact(s)")
        if selected_workflows:
            summary_parts.append(f"{len(selected_workflows)} workflow(s)")
        if selected_decisions:
            summary_parts.append(f"{len(selected_decisions)} decision(s)")
        if selected_open_loops:
            summary_parts.append(f"{len(selected_open_loops)} open loop(s)")
        if supporting_evidence:
            summary_parts.append(f"{len(supporting_evidence)} evidence item(s)")

        return CompiledContext(
            query=query,
            plan=plan,
            selected_decisions=selected_decisions,
            selected_facts=selected_facts,
            selected_workflows=selected_workflows,
            selected_open_loops=selected_open_loops,
            supporting_evidence=supporting_evidence,
            conflicts_detected=conflicts,
            omitted_due_to_budget=omitted,
            summary_text=", ".join(summary_parts) if summary_parts else "No refined context found",
            provenance_summary=provenance,
            token_estimate=total_tokens,
        )

    def _facts(self, query: str) -> list[FactRecord]:
        rows = self.fact_repo.search(query, limit=self.settings.max_promoted_items_per_type)
        if self.settings.omit_superseded_records:
            rows = [row for row in rows if not row.superseded_by]
        return rows

    def _workflows(self, query: str) -> list[WorkflowAsset]:
        rows = self.workflow_repo.search(query, limit=self.settings.max_promoted_items_per_type)
        return rows

    def _decisions(self, query: str) -> list[dict]:
        tokens = {token for token in query.lower().split() if len(token) > 2}
        rows = self.decision_catalog.list(limit=100)
        scored: list[tuple[int, dict]] = []
        for row in rows:
            hay = " ".join(
                [
                    str(row.get("title") or ""),
                    str(row.get("rationale") or ""),
                    str(row.get("impacted_entities_json") or ""),
                ]
            ).lower()
            score = sum(1 for token in tokens if token in hay)
            if tokens and score == 0:
                continue
            scored.append((score or 1, row))
        scored.sort(
            key=lambda item: (-item[0], str(item[1].get("created_at") or "")), reverse=False
        )
        return [row for _, row in scored[: self.settings.max_promoted_items_per_type]]

    def _open_loops(self, query: str) -> list[dict]:
        tokens = {token for token in query.lower().split() if len(token) > 2}
        items = self.artifact_store.list_open_loops(
            status=OpenLoopStatus.OPEN,
            limit=max(20, self.settings.max_promoted_items_per_type * 3),
        )
        out: list[tuple[int, dict]] = []
        for item in items:
            hay = f"{item.title} {item.body}".lower()
            score = sum(1 for token in tokens if token in hay)
            if tokens and score == 0:
                continue
            out.append(
                (
                    score or 1,
                    {
                        "loop_id": item.open_loop_id,
                        "title": item.title,
                        "body": item.body,
                        "priority": item.priority,
                    },
                )
            )
        out.sort(key=lambda item: (-item[0], -float(item[1]["priority"])))
        return [item for _, item in out[: self.settings.max_promoted_items_per_type]]

    def _evidence(self, query: str, *, need_backfill: bool) -> EvidenceBundle:
        limit = (
            self.settings.max_raw_evidence_items
            if need_backfill
            else min(2, self.settings.max_raw_evidence_items)
        )
        if limit <= 0:
            return EvidenceBundle()
        results = self.retriever.search(query, top_k=limit)
        items = [
            EvidenceItem(
                source_path=result.source_path,
                anchor=result.anchor,
                text=result.content,
                score=result.score,
            )
            for result in results
        ]
        bundle = EvidenceBundle(
            items=items,
            token_estimate=sum(len(item.text) // 4 for item in items),
        )
        self.validator.validate_evidence_bundle(bundle)
        return bundle

    def _conflicts(self) -> list[dict]:
        rows = self.artifact_store.list_artifacts(
            artifact_types=[DistilledArtifactType.CONFLICT],
            limit=5,
        )
        return [
            {"artifact_id": row.artifact_id, "title": row.title, "body": row.body} for row in rows
        ]

    def _append_items(
        self,
        *,
        items: list,
        current_tokens: int,
        target: list,
        omitted: list[str],
        label_attr: str,
    ) -> tuple[int, list[str]]:
        for item in items:
            if len(target) >= self.settings.max_promoted_items_per_type and target is not items:
                omitted.append(str(getattr(item, label_attr, item)))
                continue
            payload = item if isinstance(item, dict) else item
            text = self._item_text(item)
            estimate = max(1, len(text) // 4)
            if current_tokens + estimate > self.settings.max_tokens:
                omitted.append(str(getattr(item, label_attr, item)))
                continue
            target.append(payload)
            current_tokens += estimate
        return current_tokens, omitted

    @staticmethod
    def _item_text(item: object) -> str:
        if isinstance(item, FactRecord):
            return item.canonical_text
        if isinstance(item, WorkflowAsset):
            return item.steps_markdown or item.title
        if isinstance(item, EvidenceItem):
            return item.text
        if isinstance(item, dict):
            return " ".join(str(value) for value in item.values())
        return str(item)
