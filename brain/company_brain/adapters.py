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


@dataclass(frozen=True)
class GroundedAnswer:
    """Workspace-scoped grounded answer with citations."""

    workspace_id: str
    intent: str
    answer: str
    mode: str
    trajectory_id: str
    citations: tuple[dict[str, Any], ...]
    citation_gate: dict[str, Any] | None = None
    steps: int = 0


@dataclass(frozen=True)
class EntityMatch:
    """One entity-resolution candidate."""

    query: str
    source: str  # "registry" | "memory"
    semantic_id: str | None
    internal_type: str | None
    internal_id: str | None
    memory_id: str | None
    label: str
    score: float
    metadata: dict[str, Any]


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
        event_log: Any | None = None,
        feedback_store: Any | None = None,
    ) -> None:
        self.workspace = workspace
        self._state_dir = Path(state_dir).expanduser() if state_dir else None
        self._memory_store = memory_store
        self._memory_retriever = memory_retriever
        self._decision_catalog_path = decision_catalog_path
        self._context_pack_service = context_pack_service
        self._event_log = event_log
        self._feedback_store = feedback_store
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

    def event_log(self) -> Any | None:
        """Return the shared EventLog, or None when unavailable.

        EventLog is required for ``audit_trace`` and for emission of the
        ``company_brain.*`` events that audit-trace surfaces. We allow it to
        be None so unit tests with fake stores keep working — write paths
        simply skip the audit hop in that case.
        """
        if self._event_log is None:
            try:
                from brain.state.event_log import EventLog

                self._event_log = EventLog()
            except Exception as exc:  # pragma: no cover - env-dependent
                logger.debug("event log unavailable: %s", exc)
                self._event_log = None
        return self._event_log

    def feedback_store(self) -> Any:
        if self._feedback_store is None:
            from brain.intelligence.feedback_store import FeedbackStore

            try:
                from brain.config import get_settings

                settings = get_settings()
                db_path = settings.paths.db_path
            except Exception:
                db_path = workspace_memory_db(
                    self._resolve_state_dir(), self.workspace.workspace_id
                )
            self._feedback_store = FeedbackStore(db_path, event_log=self.event_log())
        return self._feedback_store

    def skills_root(self) -> Path:
        """Return the workspace skill directory (created on demand)."""
        root = self.storage_root() / "skills"
        root.mkdir(parents=True, exist_ok=True)
        return root

    # ── audit ───────────────────────────────────────────────────────────

    def _log_event(
        self,
        event_type: str,
        *,
        outputs: dict[str, Any] | None = None,
        inputs: dict[str, Any] | None = None,
        status: str = "completed",
        extra_metadata: dict[str, Any] | None = None,
    ) -> None:
        """Stamp a workspace-scoped event onto the shared EventLog.

        Every Company Brain write path calls this so :meth:`audit_trace`
        has rows to surface. Best-effort — never raises into the caller.
        """
        log = self.event_log()
        if log is None:
            return
        metadata: dict[str, Any] = {**self._meta_patch}
        if extra_metadata:
            metadata.update(extra_metadata)
        try:
            log.log_event(
                event_type=event_type,
                actor="company_brain",
                session_id=self.workspace.workspace_id,
                inputs=inputs,
                outputs=outputs,
                status=status,
                metadata=metadata,
            )
        except Exception as exc:  # pragma: no cover - audit must never block writes
            logger.debug("audit emit failed for %s: %s", event_type, exc)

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

        result = IngestResult(
            workspace_id=self.workspace.workspace_id,
            source_ref=source_ref,
            evidence_ids=(evidence_id,),
            memory_id=memory_id,
            authority=authority,
            sensitivity=assessment.level,
            safe=assessment.safe,
            dedup_hit=existing,
        )
        self._log_event(
            "company_brain.ingest",
            inputs={
                "source_ref": source_ref,
                "source_kind": source_kind,
                "promote_to_memory": promote_to_memory,
            },
            outputs={
                "evidence_ids": list(result.evidence_ids),
                "memory_id": result.memory_id,
                "authority": int(result.authority),
                "sensitivity": int(result.sensitivity),
                "safe": result.safe,
                "dedup_hit": result.dedup_hit,
            },
            extra_metadata={"source_kind": source_kind},
        )
        return result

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
        payload = {
            "decision_id": record.decision_id,
            "decision_key": decision_key,
            "title": record.title,
            "project": record.project,
        }
        self._log_event(
            "company_brain.record_decision",
            inputs={"decision_key": decision_key, "title": title},
            outputs=payload,
            extra_metadata={"decision_key": decision_key},
        )
        return payload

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
        agent_yaml_path: Path | str | None = None,
        prompt: str = "",
        *,
        skill_id: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        max_turns: int | None = None,
        session_id: str | None = None,
    ) -> Any:
        """Execute a skill via the kernel Runner.

        Either ``agent_yaml_path`` (direct YAML path) or ``skill_id``
        (resolved through :meth:`get_skill`) selects the agent. This is the
        same code path as ``sb agent run`` — Company Brain skills become
        first-class kernel agents instead of regex-parsed instruction lists.
        """
        from brain.kernel.bootstrap import KernelBootstrap
        from brain.kernel.providers import build_model_call_fn
        from brain.kernel.runner import Runner, RunnerConfig
        from brain.kernel.yaml_loader import load_agent_from_yaml

        if agent_yaml_path is None and skill_id is None:
            raise ValueError("run_skill requires either agent_yaml_path or skill_id")

        resolved_path: Path
        if agent_yaml_path is not None:
            resolved_path = Path(agent_yaml_path).expanduser().resolve()
        else:
            resolved_path = self._skill_yaml_path(skill_id or "")

        if not resolved_path.exists():
            raise FileNotFoundError(f"Agent YAML not found: {resolved_path}")
        agent_def = load_agent_from_yaml(resolved_path)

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
                "agent_yaml": str(resolved_path),
                "skill_id": skill_id or "",
            },
        )
        runner = Runner(agent_def, model_call_fn=model_call_fn, config=config)
        self._log_event(
            "company_brain.run_skill",
            inputs={
                "skill_id": skill_id or "",
                "agent_yaml": str(resolved_path),
                "provider": provider_name,
                "model": model or "",
                "max_turns": int(max_turns) if max_turns else 12,
            },
            outputs={"session_id": session_id or ""},
            extra_metadata={"skill_id": skill_id or ""},
        )
        return runner.run(prompt, session_id=session_id)

    # ── grounded answer ────────────────────────────────────────────────

    def answer(
        self,
        intent: str,
        *,
        mode: str = "grounded",
        top_k: int = 5,
        max_steps: int = 6,
    ) -> GroundedAnswer:
        """Answer a question grounded in the workspace's memories.

        ``mode="grounded"`` runs the full :class:`GroundedEnvironment` loop
        — think → retrieve → observe → answer, with citation enforcement.
        ``mode="fast"`` skips the loop: it pulls top-K hits via
        :meth:`search` and returns them as the answer body. Use fast mode
        for low-latency lookups where you only need evidence and not a
        synthesised paragraph.
        """
        if mode not in {"grounded", "fast"}:
            raise ValueError(f"invalid mode: {mode!r}")

        if mode == "fast":
            hits = self.search(intent, top_k=top_k)
            if not hits:
                body = f"No workspace evidence for: {intent}"
            else:
                body_lines = [f"Evidence for: {intent}\n"]
                for i, hit in enumerate(hits, 1):
                    body_lines.append(
                        f"[{i}] {hit.content.strip()[:400]} (memory={hit.memory_id}, "
                        f"authority={hit.authority.name.lower()})"
                    )
                body = "\n\n".join(body_lines)
            citations = tuple(
                {
                    "chunk_hash": hit.memory_id,
                    "source_path": "",
                    "score": hit.weighted_score,
                    "anchor": None,
                }
                for hit in hits
            )
            return GroundedAnswer(
                workspace_id=self.workspace.workspace_id,
                intent=intent,
                answer=body,
                mode="fast",
                trajectory_id="",
                citations=citations,
                steps=0,
            )

        from brain.grounded.harness.environment import GroundedEnvironment

        search_tool = _WorkspaceGroundedSearch(self)
        env = GroundedEnvironment(
            search_tool=search_tool,
            max_steps=max_steps,
            corpus_id=f"company_brain:{self.workspace.workspace_id}",
            enforce_citations=False,  # not all workspaces have content yet
        )
        traj = env.run(intent, top_k=top_k)
        citations = tuple(
            {
                "chunk_hash": (c.chunk_id.rsplit("#", 1)[-1] if "#" in c.chunk_id else c.chunk_id),
                "source_path": c.source_path,
                "score": float(c.score),
                "anchor": None,
            }
            for c in (traj.citations or [])
        )
        gate = traj.metadata.get("citation_gate") if hasattr(traj, "metadata") else None
        return GroundedAnswer(
            workspace_id=self.workspace.workspace_id,
            intent=intent,
            answer=traj.final_answer or "(no answer)",
            mode="grounded",
            trajectory_id=getattr(traj, "trajectory_id", ""),
            citations=citations,
            citation_gate=gate,
            steps=len(traj.steps) if hasattr(traj, "steps") else 0,
        )

    # ── skills ─────────────────────────────────────────────────────────

    def _skill_yaml_path(self, skill_id: str) -> Path:
        """Resolve a skill_id to its YAML path under the workspace skills dir.

        Layout::

            <storage_root>/skills/<slugified-id>/agent.yaml   (preferred)
            <storage_root>/skills/<slugified-id>/SKILL.md     (compiled fallback)

        The compiled SKILL.md is human-doc + kernel-agent in one file; when
        only that exists we still hand the path back so callers can choose
        to recompile or treat the markdown as the agent definition.
        """
        if not skill_id:
            raise ValueError("skill_id is required")
        slug = _skill_slug(skill_id)
        root = self.skills_root() / slug
        agent_yaml = root / "agent.yaml"
        if agent_yaml.exists():
            return agent_yaml
        skill_md = root / "SKILL.md"
        if skill_md.exists():
            return skill_md
        # Default to the (non-existent) agent.yaml — caller surfaces the
        # FileNotFoundError so they know what was expected.
        return agent_yaml

    def get_skill(
        self,
        skill_id: str,
        *,
        rebuild: bool = False,
    ) -> dict[str, Any] | None:
        """Return a compiled skill file for the workspace, or None if absent.

        When ``rebuild=True`` and a baseline exists for this workspace, the
        compiled SKILL.md is regenerated from the latest baseline so callers
        can avoid stale artifacts after a re-ingest. The default is to read
        whatever is already on disk so the call stays cheap.
        """
        if not skill_id:
            raise ValueError("skill_id is required")
        slug = _skill_slug(skill_id)
        root = self.skills_root() / slug
        skill_md = root / "SKILL.md"
        agent_yaml = root / "agent.yaml"

        if rebuild or not skill_md.exists():
            self._maybe_rebuild_skills_from_baseline()

        if not skill_md.exists() and not agent_yaml.exists():
            return None

        primary = skill_md if skill_md.exists() else agent_yaml
        return {
            "skill_id": skill_id,
            "slug": slug,
            "relative_path": str(primary.relative_to(self.storage_root())),
            "absolute_path": str(primary),
            "content": primary.read_text(encoding="utf-8"),
            "has_agent_yaml": agent_yaml.exists(),
        }

    def _maybe_rebuild_skills_from_baseline(self) -> None:
        """Best-effort: rebuild SKILL.md files from the latest baseline."""
        try:
            from .compiler import write_company_brain_skill_files
            from .store import list_company_brain_baselines, load_company_brain_baseline

            baselines = list_company_brain_baselines(
                self._resolve_state_dir(), self.workspace.workspace_id
            )
            if not baselines:
                return
            latest = baselines[0]
            report = load_company_brain_baseline(Path(latest.path))
            write_company_brain_skill_files(report, self.skills_root(), force=True)
        except Exception as exc:  # pragma: no cover - best-effort
            logger.debug("skill rebuild from baseline failed: %s", exc)

    def validate_skill(
        self,
        skill_id_or_path: str,
    ) -> dict[str, Any]:
        """Validate a workspace skill YAML.

        Accepts either a skill_id (resolved through :meth:`_skill_yaml_path`)
        or a filesystem path. Returns ``{"ok": bool, "errors": [...],
        "entry": <name>, "agents": [<name>, ...]}``.
        """
        from brain.kernel.yaml_loader import AgentDefinitionLoadError, load_agents_from_yaml

        candidate = Path(skill_id_or_path).expanduser()
        if candidate.exists():
            yaml_path = candidate.resolve()
        else:
            yaml_path = self._skill_yaml_path(skill_id_or_path)
        if not yaml_path.exists():
            return {
                "ok": False,
                "errors": [f"file not found: {yaml_path}"],
                "entry": None,
                "agents": [],
                "path": str(yaml_path),
            }
        try:
            graph = load_agents_from_yaml(yaml_path)
        except AgentDefinitionLoadError as exc:
            return {
                "ok": False,
                "errors": [str(exc)],
                "entry": None,
                "agents": [],
                "path": str(yaml_path),
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "errors": [f"unexpected: {exc}"],
                "entry": None,
                "agents": [],
                "path": str(yaml_path),
            }
        return {
            "ok": True,
            "errors": [],
            "entry": graph.entry.name,
            "agents": sorted(graph.registry.names()),
            "path": str(yaml_path),
        }

    # ── feedback ───────────────────────────────────────────────────────

    def record_feedback(
        self,
        *,
        feedback_type: str,
        context_summary: str,
        correction: str,
        session_id: str | None = None,
        turn_id: str | None = None,
        original_response: str = "",
        extra_metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Persist a user-supplied correction or rating for the workspace.

        Stores via :class:`brain.intelligence.feedback_store.FeedbackStore`
        with ``metadata.workspace_id`` stamped so a later query can scope
        feedback per tenant. Mirrors the existing ``mcp.service.record_feedback``
        pathway used by the chat surface.
        """
        from brain.intelligence.models import FeedbackRecord

        meta = {**self._meta_patch}
        if extra_metadata:
            meta.update(extra_metadata)
        record = FeedbackRecord(
            feedback_id="",
            feedback_type=feedback_type,
            context_summary=context_summary,
            correction=correction,
            session_id=session_id,
            turn_id=turn_id,
            original_response=original_response,
            metadata=meta,
        )
        stored = self.feedback_store().add(record)
        payload = stored.to_dict()
        self._log_event(
            "company_brain.record_feedback",
            inputs={"feedback_type": feedback_type, "session_id": session_id},
            outputs={"feedback_id": payload["feedback_id"]},
            extra_metadata={"feedback_type": feedback_type},
        )
        return payload

    # ── open loops ─────────────────────────────────────────────────────

    def find_open_loops(
        self,
        *,
        limit: int = 50,
        include_memories: bool = True,
    ) -> list[dict[str, Any]]:
        """Find open work in the workspace.

        Two sources merged:
          * vault scan under ``workspace.root_path`` via
            :func:`brain.open_loops.scan_open_loops` (TODO/OPENLOOP/GFM tasks);
          * (optional) workspace LTM rows with ``category == "open_loop"``.
        """
        from brain.open_loops import scan_open_loops

        out: list[dict[str, Any]] = []
        root = Path(self.workspace.root_path).expanduser() if self.workspace.root_path else None
        if root is not None and root.exists():
            try:
                out.extend(scan_open_loops(root, limit=limit))
            except Exception as exc:  # pragma: no cover
                logger.debug("scan_open_loops failed: %s", exc)
        if include_memories:
            try:
                store = self.memory_store()
                rows = store.ltm_list(
                    category="open_loop",
                    limit=limit,
                    metadata_filter={"workspace_id": self.workspace.workspace_id},
                )
                for memory in rows:
                    out.append(
                        {
                            "path": memory.metadata.get("source_path", ""),
                            "line": int(memory.metadata.get("line", 0) or 0),
                            "kind": "MEMORY",
                            "text": memory.content[:280],
                            "memory_id": memory.memory_id,
                            "priority_score": int(memory.importance * 100),
                        }
                    )
            except Exception as exc:  # pragma: no cover
                logger.debug("memory open-loop scan failed: %s", exc)
        out.sort(key=lambda item: -int(item.get("priority_score", 0)))
        return out[: max(1, int(limit))]

    # ── entities ───────────────────────────────────────────────────────

    def resolve_entity(
        self,
        query: str,
        *,
        kind: str | None = None,
        limit: int = 5,
    ) -> list[EntityMatch]:
        """Resolve a name or semantic_id to entity candidates.

        Resolution order:
          1. :class:`brain.identity.registry.EntityRegistry.get(query)` —
             treats ``query`` as a semantic_id.
          2. Workspace LTM scan: returns memories whose ``entities`` list
             contains the query (case-insensitive), optionally filtered by
             ``kind`` against ``metadata.entity_kind``.
        """
        if not query or not query.strip():
            return []
        normalized = query.strip()
        matches: list[EntityMatch] = []

        # Registry lookup first.
        try:
            from brain.identity.registry import EntityRegistry

            registry = EntityRegistry(
                workspace_knowledge_db(self._resolve_state_dir(), self.workspace.workspace_id)
            )
            registry_hit = registry.get(normalized)
            if registry_hit is not None:
                matches.append(
                    EntityMatch(
                        query=normalized,
                        source="registry",
                        semantic_id=registry_hit.get("semantic_id"),
                        internal_type=registry_hit.get("internal_type"),
                        internal_id=registry_hit.get("internal_id"),
                        memory_id=None,
                        label=normalized,
                        score=1.0,
                        metadata=registry_hit,
                    )
                )
        except Exception as exc:  # pragma: no cover - registry init may fail
            logger.debug("entity registry lookup failed: %s", exc)

        # Memory scan.
        needle = normalized.lower()
        try:
            store = self.memory_store()
            memories = store.ltm_list(
                limit=max(50, limit * 5),
                metadata_filter={"workspace_id": self.workspace.workspace_id},
            )
            for memory in memories:
                entities = [str(e).lower() for e in (memory.entities or [])]
                if needle not in entities and not any(needle in e for e in entities):
                    continue
                if kind and memory.metadata.get("entity_kind") != kind:
                    continue
                matches.append(
                    EntityMatch(
                        query=normalized,
                        source="memory",
                        semantic_id=None,
                        internal_type=memory.category,
                        internal_id=memory.memory_id,
                        memory_id=memory.memory_id,
                        label=memory.content[:80],
                        score=float(memory.importance),
                        metadata={
                            "source_kind": memory.metadata.get("source_kind"),
                            "authority": memory.metadata.get("authority"),
                            "entities": list(memory.entities or []),
                        },
                    )
                )
        except Exception as exc:  # pragma: no cover
            logger.debug("memory entity scan failed: %s", exc)

        # Keep registry hit at the top, then by score.
        registry_matches = [m for m in matches if m.source == "registry"]
        memory_matches = sorted(
            (m for m in matches if m.source == "memory"),
            key=lambda m: (-m.score, m.memory_id or ""),
        )
        return (registry_matches + memory_matches)[: max(1, int(limit))]

    # ── audit ──────────────────────────────────────────────────────────

    def audit_trace(
        self,
        *,
        limit: int = 50,
        event_type: str | None = None,
        include_tool_calls: bool = False,
    ) -> dict[str, Any]:
        """Return recent Company Brain events scoped to the workspace.

        Reads from the shared :class:`EventLog`, filtered by
        ``session_id == workspace_id``. When ``event_type`` is supplied it
        further narrows by exact match (e.g. ``"company_brain.ingest"``).
        """
        log = self.event_log()
        if log is None:
            return {
                "workspace_id": self.workspace.workspace_id,
                "events": [],
                "tool_calls": [],
                "note": "event log unavailable",
            }
        try:
            events = log.list_events(
                limit=limit,
                event_type=event_type,
                session_id=self.workspace.workspace_id,
            )
        except Exception as exc:  # pragma: no cover
            logger.debug("audit list_events failed: %s", exc)
            events = []
        tool_calls: list[dict[str, Any]] = []
        if include_tool_calls:
            try:
                tool_calls = log.list_tool_calls(
                    limit=limit,
                    session_id=self.workspace.workspace_id,
                )
            except Exception as exc:  # pragma: no cover
                logger.debug("audit list_tool_calls failed: %s", exc)
                tool_calls = []
        return {
            "workspace_id": self.workspace.workspace_id,
            "events": events,
            "tool_calls": tool_calls,
        }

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


def _skill_slug(skill_id: str) -> str:
    """Mirror the slug rule the compiler uses for SKILL.md directory names."""
    import re as _re

    text = _re.sub(r"[^a-zA-Z0-9]+", "-", skill_id.strip().lower()).strip("-")
    return text[:72] if text else "skill"


class _WorkspaceGroundedSearch:
    """Adapter that lets :class:`GroundedEnvironment` drive workspace search.

    Duck-types the :class:`GroundedVectorSearch` interface — only ``.search``
    is needed. We delegate to :meth:`CompanyBrainAdapter.search` so the
    grounded loop sees the same authority-weighted, workspace-scoped hits.
    """

    def __init__(self, adapter: "CompanyBrainAdapter") -> None:
        self._adapter = adapter

    def search(self, request: Any) -> Any:
        from brain.grounded.retrieval.contracts import (
            RetrievalResponse,
            RetrievedChunk,
        )

        hits = self._adapter.search(request.query, top_k=request.top_k)
        chunks: list[RetrievedChunk] = []
        total_tokens = 0
        for hit in hits:
            token_est = max(1, len(hit.content) // 4)
            if request.token_budget > 0 and total_tokens + token_est > request.token_budget:
                break
            chunks.append(
                RetrievedChunk(
                    chunk_id=hit.memory_id,
                    content=hit.content,
                    source_path=hit.reason or hit.category,
                    score=hit.weighted_score,
                    metadata={
                        "category": hit.category,
                        "status": hit.status,
                        "authority": int(hit.authority),
                    },
                    token_estimate=token_est,
                )
            )
            total_tokens += token_est
        return RetrievalResponse(
            corpus_id=request.corpus_id,
            query=request.query,
            chunks=chunks,
            total_token_estimate=total_tokens,
        )


__all__ = [
    "CompanyBrainAdapter",
    "EntityMatch",
    "GroundedAnswer",
    "IngestResult",
    "SearchHit",
]
