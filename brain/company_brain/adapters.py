"""Adapter wiring Company Brain into the shared SecondBrain substrate.

The adapter is the single integration point between a *workspace* (see
:mod:`brain.company_brain.workspace`) and the existing memory, decision,
context-pack and kernel infrastructure. It deliberately owns **no storage** of
its own — every persistence call routes to:

* :class:`brain.memory.store.MemoryStore` — durable long-term memory plus
  source-evidence units (already governs FTS, semantic, dedup, supersession);
* :class:`brain.decisions.catalog.DecisionCatalog` — namespaced decisions under
  the canonical ``company.*`` registry;
* :class:`brain.context_packs.service.ContextPackService` — task-aware context
  packs with conflict + open-loop integration;
* :func:`brain.kernel.yaml_loader.load_agent_from_yaml` +
  :class:`brain.kernel.runner.Runner` — governed skill execution with kernel
  guardrails, approvals and retry policies.

Every record written by the adapter is stamped with the workspace metadata
patch from :func:`brain.company_brain.workspace.workspace_metadata` so the
existing ``metadata_filter`` paths in MemoryStore / MemoryRetriever scope
reads to a single tenant without schema changes.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

# brain.memory.* is imported lazily inside the methods that need it — the
# package has a circular-import path through brain.ingest, so we keep the
# top-level imports light.

from .policies import (
    SensitivityAssessment,
    SensitivityLevel,
    SourceAuthority,
    authority_for,
    authority_weight,
    classify_sensitivity,
)
from .workspace import (
    CompanyBrainWorkspaceConfig,
    CompanyBrainWorkspaceRegistry,
    ensure_workspace_storage,
    workspace_knowledge_db,
    workspace_memory_db,
    workspace_metadata,
    workspace_vector_root,
)

logger = logging.getLogger(__name__)


class _PermissiveMemoryPolicy:
    """Fallback MemoryPolicy that accepts pending+active when settings unavailable.

    Matches the contract of :class:`brain.memory.policy.MemoryPolicy` for the
    methods that :class:`MemoryRetriever` calls.
    """

    def include_status(self, status: str) -> bool:
        return status in {"active", "pending"}

    def can_auto_promote(self, category: str, *, source_type: str, confidence: float) -> bool:
        return False

    def new_memory_status(self, category: str, *, source_type: str, confidence: float) -> str:
        return "pending"


@dataclass(frozen=True)
class IngestResult:
    """Outcome of an ingest call."""

    workspace_id: str
    source_ref: str
    evidence_ids: tuple[str, ...]
    memory_id: str | None
    authority: SourceAuthority
    sensitivity: SensitivityLevel
    safe: bool
    dedup_hit: bool


@dataclass(frozen=True)
class SearchHit:
    """Workspace-scoped retrieval hit with authority-weighted score."""

    memory_id: str
    content: str
    category: str
    status: str
    raw_score: float
    weighted_score: float
    authority: SourceAuthority
    reason: str


class CompanyBrainAdapter:
    """Workspace-scoped façade over the SecondBrain substrate.

    Each adapter owns *its own* MemoryStore and DecisionCatalog rooted at a
    dedicated directory under ``<state_dir>/company_brain/<workspace_id>/``.
    Workspaces never share storage with each other or with the global
    SecondBrain memory store — physical isolation, not metadata filtering.

    Construction is lazy: backends are only built on first read/write so
    tests and short-lived CLI calls can inject fakes via the constructor.
    """

    def __init__(
        self,
        workspace: CompanyBrainWorkspaceConfig,
        *,
        state_dir: Path | str | None = None,
        memory_store: Any | None = None,
        memory_retriever: Any | None = None,
        decision_catalog_path: Path | None = None,
        context_pack_service: Any | None = None,
    ) -> None:
        self.workspace = workspace
        self._state_dir = Path(state_dir).expanduser() if state_dir else None
        self._memory_store = memory_store
        self._memory_retriever = memory_retriever
        self._decision_catalog_path = decision_catalog_path
        self._context_pack_service = context_pack_service
        self._meta_patch = workspace_metadata(workspace.workspace_id)

    # ── construction helpers ────────────────────────────────────────────

    @classmethod
    def for_workspace(
        cls,
        workspace_id: str,
        *,
        state_dir: Path | str | None = None,
    ) -> "CompanyBrainAdapter":
        from brain.config import get_state_dir

        resolved_state_dir = Path(state_dir) if state_dir else get_state_dir()
        registry = CompanyBrainWorkspaceRegistry(resolved_state_dir)
        workspace = registry.get(workspace_id)
        if workspace is None:
            raise KeyError(f"Unknown Company Brain workspace: {workspace_id!r}")
        return cls(workspace, state_dir=resolved_state_dir)

    def _resolve_state_dir(self) -> Path:
        if self._state_dir is not None:
            return self._state_dir
        from brain.config import get_state_dir

        self._state_dir = get_state_dir()
        return self._state_dir

    def storage_root(self) -> Path:
        """Return the storage root for this workspace, creating it if needed."""
        return ensure_workspace_storage(self._resolve_state_dir(), self.workspace.workspace_id)

    # ── lazy backends ───────────────────────────────────────────────────

    def memory_store(self) -> Any:
        if self._memory_store is None:
            from brain.memory.store import MemoryStore

            self.storage_root()  # materialise dir + run migrations
            self._memory_store = MemoryStore(
                workspace_memory_db(self._resolve_state_dir(), self.workspace.workspace_id)
            )
        return self._memory_store

    def memory_retriever(self) -> Any:
        if self._memory_retriever is None:
            from brain.memory.policy import MemoryPolicy
            from brain.memory.retriever import MemoryRetriever

            try:
                from brain.config import get_settings

                settings = get_settings()
                policy = MemoryPolicy(settings.memory)
                token_budget = settings.memory.token_budget
                topk_semantic = settings.memory.retrieval.topk_semantic
                topk_fts = settings.memory.retrieval.topk_fts
            except Exception:
                # Settings unavailable in some unit-test contexts. Fall back
                # to permissive defaults so the retriever still works.
                policy = _PermissiveMemoryPolicy()
                token_budget = 800
                topk_semantic = 30
                topk_fts = 30
            self._memory_retriever = MemoryRetriever(
                self.memory_store(),
                policy=policy,
                token_budget=token_budget,
                topk_semantic=topk_semantic,
                topk_fts=topk_fts,
            )
        return self._memory_retriever

    def decision_catalog(self) -> Any:
        from brain.decisions.catalog import DecisionCatalog

        self.storage_root()  # materialise dir + run migrations
        path = self._decision_catalog_path or workspace_knowledge_db(
            self._resolve_state_dir(), self.workspace.workspace_id
        )
        return DecisionCatalog(path)

    def vector_root(self) -> Path:
        """Return the per-workspace vector backend persist root."""
        return workspace_vector_root(self._resolve_state_dir(), self.workspace.workspace_id)

    def context_pack_service(self) -> Any:
        if self._context_pack_service is None:
            from brain.context_packs.service import ContextPackService

            self._context_pack_service = ContextPackService()
        return self._context_pack_service

    # ── ingest ──────────────────────────────────────────────────────────

    def ingest_source(
        self,
        *,
        source_ref: str,
        source_kind: str,
        content: str,
        anchor: str = "",
        entities: Iterable[str] | None = None,
        extra_metadata: dict[str, Any] | None = None,
        promote_to_memory: bool = True,
    ) -> IngestResult:
        """Ingest a single source unit into the shared substrate.

        Writes one or more :class:`SourceEvidenceUnit` rows (chunked content
        already comes in as one ``content`` blob here — caller may invoke
        repeatedly for multi-chunk documents) and, when ``promote_to_memory``
        is true, also writes a single :class:`LongTermMemory` summary entry.

        Sensitivity gating: when the configured ``SB_CONTENT_SAFETY_MODE`` is
        ``block`` and the scanner flags an injection pattern, content is still
        stored but the ``safe`` flag is set to ``False`` and the metadata
        records the rule ids so downstream policies can suppress it.
        """
        from brain.memory.evidence import make_source_evidence_id
        from brain.memory.models import LongTermMemory, SourceEvidenceUnit
        from brain.memory.store import content_hash

        text = content.strip()
        if not text:
            raise ValueError("ingest_source: content cannot be empty")

        authority = authority_for(source_kind)
        assessment: SensitivityAssessment = classify_sensitivity(
            text,
            source_kind=source_kind,
            workspace_default=self.workspace.sensitivity_floor,
        )
        chunk_hash = content_hash(text)
        evidence_id = make_source_evidence_id(source_ref, 0, chunk_hash)

        meta = self._compose_metadata(
            authority=authority,
            assessment=assessment,
            source_kind=source_kind,
            extra=extra_metadata,
        )

        unit = SourceEvidenceUnit(
            evidence_id=evidence_id,
            source_type=source_kind,
            source_ref=source_ref,
            anchor=anchor or source_ref,
            content=text,
            content_hash=chunk_hash,
            entities=list(entities or []),
            metadata=meta,
        )

        store = self.memory_store()
        existing = store.source_evidence_get(evidence_id) is not None
        store.source_evidence_upsert(unit)

        memory_id: str | None = None
        if promote_to_memory:
            memory = LongTermMemory(
                memory_id="",
                status="active" if authority >= SourceAuthority.DECISION else "pending",
                category=self._memory_category(source_kind),
                content=text,
                content_hash=chunk_hash,
                importance=authority_weight(authority),
                source_type=source_kind,
                entities=list(entities or []),
                metadata=meta,
            )
            stored = store.ltm_add(memory, dedup=True)
            memory_id = stored.memory_id

        return IngestResult(
            workspace_id=self.workspace.workspace_id,
            source_ref=source_ref,
            evidence_ids=(evidence_id,),
            memory_id=memory_id,
            authority=authority,
            sensitivity=assessment.level,
            safe=assessment.safe,
            dedup_hit=existing,
        )

    # ── search ──────────────────────────────────────────────────────────

    def search(
        self,
        query: str,
        *,
        top_k: int = 12,
        category: str | None = None,
        fusion: str = "rrf",
        min_authority: SourceAuthority | None = None,
    ) -> list[SearchHit]:
        """Workspace-scoped hybrid search.

        Pipeline:
        1. :meth:`MemoryRetriever.search` runs hybrid BM25 + semantic + RRF.
        2. Post-filter results by ``workspace_id`` metadata.
        3. Re-weight each hit by :func:`authority_weight` so authoritative
           sources (ADR, policy) outrank chat snippets at equal raw score.
        """
        retriever = self.memory_retriever()
        store = self.memory_store()

        raw_hits = retriever.search(
            query,
            top_k=max(top_k * 3, top_k + 10),
            category=category,
            fusion=fusion,
        )

        out: list[SearchHit] = []
        for hit in raw_hits:
            memory = store.ltm_get(hit.memory_id)
            if memory is None:
                continue
            ws_id = memory.metadata.get("workspace_id") if memory.metadata else None
            if ws_id != self.workspace.workspace_id:
                continue
            kind = memory.metadata.get("source_kind") if memory.metadata else None
            authority = authority_for(kind or memory.source_type)
            if min_authority is not None and authority < min_authority:
                continue
            weight = 0.5 + 0.5 * authority_weight(authority)
            out.append(
                SearchHit(
                    memory_id=memory.memory_id,
                    content=memory.content,
                    category=memory.category,
                    status=memory.status,
                    raw_score=hit.score,
                    weighted_score=hit.score * weight,
                    authority=authority,
                    reason=hit.reason or hit.source,
                )
            )

        out.sort(key=lambda h: (-h.weighted_score, h.memory_id))
        return out[: max(1, int(top_k))]

    # ── decisions ───────────────────────────────────────────────────────

    def record_decision(
        self,
        *,
        decision_key: str,
        title: str,
        rationale: str | None = None,
        alternatives: Iterable[str] | None = None,
        impacted_entities: Iterable[str] | None = None,
        source_path: str = "",
        line_no: int = 0,
    ) -> dict[str, Any]:
        """Record a decision via the shared :class:`DecisionCatalog`.

        ``decision_key`` is validated against the canonical company namespace
        (``company.source.ingest``, ``company.skill.execution``, …). The
        ``project`` column is stamped with the workspace id so existing
        catalog filters (``DecisionCatalog.list(project=...)``) work without
        modification.
        """
        from brain.decisions.catalog import DecisionRecord, _mk_decision_id
        from brain.decisions.namespace import validate_decision_key

        if not validate_decision_key(decision_key):
            raise ValueError(f"Invalid decision key: {decision_key!r}")
        if not decision_key.startswith("company."):
            logger.warning(
                "record_decision called with non-company key %s — recording anyway",
                decision_key,
            )

        catalog = self.decision_catalog()
        ref_path = source_path or f"workspace://{self.workspace.workspace_id}"
        record = DecisionRecord(
            decision_id=_mk_decision_id(ref_path, int(line_no or 0), title),
            title=title,
            rationale=rationale,
            alternatives=list(alternatives or []),
            impacted_entities=list(impacted_entities or []),
            source_path=ref_path,
            line_no=int(line_no or 0),
            project=self.workspace.workspace_id,
        )
        catalog._upsert(record)  # noqa: SLF001 — public surface upserts via extract_from_markdown only
        return {
            "decision_id": record.decision_id,
            "decision_key": decision_key,
            "title": record.title,
            "project": record.project,
        }

    def list_decisions(self, *, limit: int = 100) -> list[dict[str, Any]]:
        catalog = self.decision_catalog()
        return catalog.list(project=self.workspace.workspace_id, limit=limit)

    # ── context packs ──────────────────────────────────────────────────

    def build_context_pack(
        self,
        intent: str,
        *,
        top_k: int = 12,
        web_mode: str = "off",
    ) -> Any:
        """Build a task-aware ContextPackV2 scoped to the workspace.

        The :class:`ContextPackService` does the heavy lifting (durable facts,
        evidence, decisions, open loops, conflict detection). The adapter
        only injects workspace context as an intent prefix so the existing
        retrieval profile selects workspace-tagged memories.
        """
        service = self.context_pack_service()
        scoped_intent = f"[workspace:{self.workspace.workspace_id}] {intent}".strip()
        return service.build(intent=scoped_intent, top_k=top_k, web_mode=web_mode)

    # ── skills ──────────────────────────────────────────────────────────

    def run_skill(
        self,
        agent_yaml_path: Path | str,
        prompt: str,
        *,
        provider: str | None = None,
        model: str | None = None,
        max_turns: int | None = None,
        session_id: str | None = None,
    ) -> Any:
        """Execute a skill via the kernel Runner.

        ``agent_yaml_path`` points at a kernel-compatible YAML
        :class:`brain.kernel.agent_definition.AgentDefinition` (see
        ``sb agent validate``). This is the same code path as ``sb agent run``
        — Company Brain skills become first-class kernel agents instead of
        regex-parsed instruction lists.
        """
        from brain.kernel.bootstrap import KernelBootstrap
        from brain.kernel.providers import build_model_call_fn
        from brain.kernel.runner import Runner, RunnerConfig
        from brain.kernel.yaml_loader import load_agent_from_yaml

        agent_path = Path(agent_yaml_path).expanduser().resolve()
        if not agent_path.exists():
            raise FileNotFoundError(f"Agent YAML not found: {agent_path}")
        agent_def = load_agent_from_yaml(agent_path)

        provider_name = provider or agent_def.metadata.get("provider", "anthropic")
        model_call_fn = build_model_call_fn(
            provider_name,
            model=model,
        )

        bootstrap = KernelBootstrap.create()
        config = RunnerConfig(
            hooks=bootstrap.hooks(),
            max_turns=int(max_turns) if max_turns else 12,
            metadata={
                "workspace_id": self.workspace.workspace_id,
                "tenant": "company_brain",
                "agent_yaml": str(agent_path),
            },
        )
        runner = Runner(agent_def, model_call_fn=model_call_fn, config=config)
        return runner.run(prompt, session_id=session_id)

    # ── internals ───────────────────────────────────────────────────────

    def _compose_metadata(
        self,
        *,
        authority: SourceAuthority,
        assessment: SensitivityAssessment,
        source_kind: str,
        extra: dict[str, Any] | None,
    ) -> dict[str, Any]:
        meta: dict[str, Any] = {
            **self._meta_patch,
            "source_kind": source_kind,
            "authority": int(authority),
            "authority_label": authority.name.lower(),
            "sensitivity": int(assessment.level),
            "sensitivity_label": assessment.level.name.lower(),
            "safety_safe": assessment.safe,
        }
        if assessment.rule_ids:
            meta["safety_rules"] = list(assessment.rule_ids)
        if extra:
            for key, value in extra.items():
                if key in self._meta_patch:
                    continue
                meta[str(key)] = value
        return meta

    @staticmethod
    def _memory_category(source_kind: str) -> str:
        kind = (source_kind or "").strip().lower()
        if kind in {"decision", "memo", "adr"}:
            return "decision"
        if kind in {"policy", "compliance"}:
            return "policy"
        if kind in {"doc", "readme", "notion", "confluence", "wiki"}:
            return "knowledge"
        if kind in {"chat", "slack", "teams", "discord"}:
            return "conversation"
        if kind in {"email", "gmail"}:
            return "communication"
        if kind in {"issue", "github_issue", "linear", "asana"}:
            return "issue"
        return "knowledge"


__all__ = [
    "CompanyBrainAdapter",
    "IngestResult",
    "SearchHit",
]
