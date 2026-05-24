"""Kernel-level tool functions exposing Company Brain over MCP.

Each function returns plain JSON-safe dicts so they round-trip cleanly through
the SecondBrain MCP server. Heavy lifting is delegated to
:class:`brain.company_brain.adapters.CompanyBrainAdapter`, which itself
delegates to :class:`brain.memory.store.MemoryStore`,
:class:`brain.decisions.catalog.DecisionCatalog`,
:class:`brain.context_packs.service.ContextPackService` and the kernel runner.

The :func:`register_company_brain_tools` registrar mirrors
:mod:`brain.ontology.tools.register_ontology_tools` — drop the call into the
MCP server bootstrap and the tools become discoverable.
"""

from __future__ import annotations

import logging
from typing import Any

from brain.config import get_state_dir

from .adapters import CompanyBrainAdapter
from .workspace import CompanyBrainWorkspaceRegistry

logger = logging.getLogger(__name__)


# ── helpers ────────────────────────────────────────────────────────────────


def _adapter(workspace_id: str) -> CompanyBrainAdapter:
    return CompanyBrainAdapter.for_workspace(workspace_id, state_dir=get_state_dir())


def _err(message: str, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"error": message}
    payload.update(extra)
    return payload


# ── tool functions ────────────────────────────────────────────────────────


def company_brain_list_workspaces() -> dict[str, Any]:
    """List Company Brain workspaces registered in the local state."""
    try:
        registry = CompanyBrainWorkspaceRegistry(get_state_dir())
        workspaces = [
            {
                "workspace_id": ws.workspace_id,
                "name": ws.name,
                "root_path": ws.root_path,
                "connectors": list(ws.connectors),
                "owner": ws.owner,
                "sensitivity_floor": int(ws.sensitivity_floor),
            }
            for ws in registry.list()
        ]
        return {"workspaces": workspaces, "count": len(workspaces)}
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug("company_brain_list_workspaces failed: %s", exc)
        return _err(str(exc), workspaces=[])


def company_brain_search(
    workspace_id: str,
    query: str,
    top_k: int = 12,
    min_authority: int | None = None,
) -> dict[str, Any]:
    """Workspace-scoped hybrid search (BM25 + semantic + RRF + authority)."""
    try:
        from .policies import SourceAuthority

        adapter = _adapter(workspace_id)
        floor = SourceAuthority(int(min_authority)) if min_authority is not None else None
        hits = adapter.search(query, top_k=top_k, min_authority=floor)
        return {
            "workspace_id": workspace_id,
            "query": query,
            "hits": [
                {
                    "memory_id": hit.memory_id,
                    "content": hit.content,
                    "category": hit.category,
                    "status": hit.status,
                    "raw_score": hit.raw_score,
                    "weighted_score": hit.weighted_score,
                    "authority": int(hit.authority),
                    "authority_label": hit.authority.name.lower(),
                    "reason": hit.reason,
                }
                for hit in hits
            ],
        }
    except Exception as exc:
        logger.debug("company_brain_search failed: %s", exc)
        return _err(str(exc), workspace_id=workspace_id, query=query, hits=[])


def company_brain_ingest(
    workspace_id: str,
    source_ref: str,
    source_kind: str,
    content: str,
    anchor: str = "",
    promote_to_memory: bool = True,
) -> dict[str, Any]:
    """Ingest a source unit into the shared memory + evidence stores."""
    try:
        adapter = _adapter(workspace_id)
        result = adapter.ingest_source(
            source_ref=source_ref,
            source_kind=source_kind,
            content=content,
            anchor=anchor,
            promote_to_memory=promote_to_memory,
        )
        return {
            "workspace_id": result.workspace_id,
            "source_ref": result.source_ref,
            "evidence_ids": list(result.evidence_ids),
            "memory_id": result.memory_id,
            "authority": int(result.authority),
            "authority_label": result.authority.name.lower(),
            "sensitivity": int(result.sensitivity),
            "sensitivity_label": result.sensitivity.name.lower(),
            "safe": result.safe,
            "dedup_hit": result.dedup_hit,
        }
    except Exception as exc:
        logger.debug("company_brain_ingest failed: %s", exc)
        return _err(str(exc), workspace_id=workspace_id, source_ref=source_ref)


def company_brain_context_pack(
    workspace_id: str,
    intent: str,
    top_k: int = 12,
) -> dict[str, Any]:
    """Build a task-aware ContextPackV2 for the workspace and return JSON."""
    try:
        adapter = _adapter(workspace_id)
        pack = adapter.build_context_pack(intent, top_k=top_k)
        if hasattr(pack, "model_dump"):
            return {
                "workspace_id": workspace_id,
                "intent": intent,
                "pack": pack.model_dump(mode="json"),
            }
        if isinstance(pack, dict):
            return {"workspace_id": workspace_id, "intent": intent, "pack": pack}
        return {"workspace_id": workspace_id, "intent": intent, "pack": str(pack)}
    except Exception as exc:
        logger.debug("company_brain_context_pack failed: %s", exc)
        return _err(str(exc), workspace_id=workspace_id, intent=intent)


def company_brain_record_decision(
    workspace_id: str,
    decision_key: str,
    title: str,
    rationale: str | None = None,
    alternatives: list[str] | None = None,
    impacted_entities: list[str] | None = None,
) -> dict[str, Any]:
    """Record a Company Brain decision through the canonical catalog."""
    try:
        adapter = _adapter(workspace_id)
        record = adapter.record_decision(
            decision_key=decision_key,
            title=title,
            rationale=rationale,
            alternatives=alternatives or [],
            impacted_entities=impacted_entities or [],
        )
        return {"workspace_id": workspace_id, "decision": record}
    except Exception as exc:
        logger.debug("company_brain_record_decision failed: %s", exc)
        return _err(str(exc), workspace_id=workspace_id, decision_key=decision_key)


def company_brain_list_decisions(
    workspace_id: str,
    limit: int = 50,
) -> dict[str, Any]:
    """List the most recent Company Brain decisions for the workspace."""
    try:
        adapter = _adapter(workspace_id)
        return {
            "workspace_id": workspace_id,
            "decisions": adapter.list_decisions(limit=limit),
        }
    except Exception as exc:
        logger.debug("company_brain_list_decisions failed: %s", exc)
        return _err(str(exc), workspace_id=workspace_id, decisions=[])


# ── registration helper ──────────────────────────────────────────────────


def register_company_brain_tools(registry: Any) -> None:
    """Register Company Brain MCP tool specs into *registry*.

    Companion to :func:`brain.ontology.tools.register_ontology_tools`. All
    tools default to ``READ_ONLY`` except ``ingest`` and ``record-decision``,
    which write to the shared substrate and run as ``LOCAL_WRITE`` so the
    kernel policy can require an explicit allowlist.
    """
    from brain.kernel.contracts import SafetyClass, ToolArgSchema, ToolSpec

    registry.register(
        ToolSpec(
            tool_id="company_brain.list-workspaces",
            name="Company Brain List Workspaces",
            description="List Company Brain workspaces registered in the local state.",
            safety_class=SafetyClass.READ_ONLY,
            idempotent=True,
            args_schema=[],
            requires_permission=[],
            allowlisted_agents=["*"],
        ),
        fn=company_brain_list_workspaces,
    )

    registry.register(
        ToolSpec(
            tool_id="company_brain.search",
            name="Company Brain Search",
            description=(
                "Workspace-scoped hybrid search over Company Brain memories "
                "(BM25 + semantic + RRF + authority re-weighting)."
            ),
            safety_class=SafetyClass.READ_ONLY,
            idempotent=True,
            args_schema=[
                ToolArgSchema(
                    name="workspace_id",
                    type="string",
                    required=True,
                    description="Company Brain workspace identifier.",
                ),
                ToolArgSchema(
                    name="query", type="string", required=True, description="Search query string."
                ),
                ToolArgSchema(
                    name="top_k",
                    type="integer",
                    required=False,
                    default=12,
                    description="Maximum number of hits to return.",
                ),
                ToolArgSchema(
                    name="min_authority",
                    type="integer",
                    required=False,
                    description="Minimum SourceAuthority (1=scratch, 8=policy).",
                ),
            ],
            requires_permission=[],
            allowlisted_agents=["*"],
        ),
        fn=company_brain_search,
    )

    registry.register(
        ToolSpec(
            tool_id="company_brain.ingest",
            name="Company Brain Ingest",
            description=(
                "Ingest a single source unit into the shared memory + evidence stores, "
                "stamped with the workspace id, source authority and sensitivity tier."
            ),
            safety_class=SafetyClass.LOCAL_WRITE,
            idempotent=True,
            args_schema=[
                ToolArgSchema(
                    name="workspace_id",
                    type="string",
                    required=True,
                    description="Company Brain workspace identifier.",
                ),
                ToolArgSchema(
                    name="source_ref",
                    type="string",
                    required=True,
                    description="Stable reference to the source (path, URL, or external id).",
                ),
                ToolArgSchema(
                    name="source_kind",
                    type="string",
                    required=True,
                    description="Canonical source kind (adr, doc, chat, email, issue, …).",
                ),
                ToolArgSchema(
                    name="content",
                    type="string",
                    required=True,
                    description="Raw text content of the source unit.",
                ),
                ToolArgSchema(
                    name="anchor",
                    type="string",
                    required=False,
                    default="",
                    description="Anchor within the source (heading slug, line range, …).",
                ),
                ToolArgSchema(
                    name="promote_to_memory",
                    type="boolean",
                    required=False,
                    default=True,
                    description="Also write a LongTermMemory summary entry.",
                ),
            ],
            requires_permission=[],
            allowlisted_agents=["*"],
        ),
        fn=company_brain_ingest,
    )

    registry.register(
        ToolSpec(
            tool_id="company_brain.context-pack",
            name="Company Brain Context Pack",
            description=(
                "Build a task-aware ContextPackV2 scoped to a Company Brain workspace, "
                "with durable facts, evidence, decisions and conflict detection."
            ),
            safety_class=SafetyClass.READ_ONLY,
            idempotent=True,
            args_schema=[
                ToolArgSchema(
                    name="workspace_id",
                    type="string",
                    required=True,
                    description="Company Brain workspace identifier.",
                ),
                ToolArgSchema(
                    name="intent",
                    type="string",
                    required=True,
                    description="Task or question driving the pack.",
                ),
                ToolArgSchema(
                    name="top_k",
                    type="integer",
                    required=False,
                    default=12,
                    description="Maximum evidence items to include.",
                ),
            ],
            requires_permission=[],
            allowlisted_agents=["*"],
        ),
        fn=company_brain_context_pack,
    )

    registry.register(
        ToolSpec(
            tool_id="company_brain.record-decision",
            name="Company Brain Record Decision",
            description=(
                "Record a Company Brain decision under the canonical company.* namespace "
                "via the shared DecisionCatalog."
            ),
            safety_class=SafetyClass.LOCAL_WRITE,
            idempotent=True,
            args_schema=[
                ToolArgSchema(
                    name="workspace_id",
                    type="string",
                    required=True,
                    description="Company Brain workspace identifier.",
                ),
                ToolArgSchema(
                    name="decision_key",
                    type="string",
                    required=True,
                    description="Dotted decision key (company.skill.execution, …).",
                ),
                ToolArgSchema(
                    name="title", type="string", required=True, description="Short decision title."
                ),
                ToolArgSchema(
                    name="rationale",
                    type="string",
                    required=False,
                    description="Why this decision was made.",
                ),
                ToolArgSchema(
                    name="alternatives",
                    type="array",
                    required=False,
                    description="Considered alternatives.",
                    default=[],
                ),
                ToolArgSchema(
                    name="impacted_entities",
                    type="array",
                    required=False,
                    description="Entities affected by the decision.",
                    default=[],
                ),
            ],
            requires_permission=[],
            allowlisted_agents=["*"],
        ),
        fn=company_brain_record_decision,
    )

    registry.register(
        ToolSpec(
            tool_id="company_brain.list-decisions",
            name="Company Brain List Decisions",
            description="List recent decisions recorded for the workspace.",
            safety_class=SafetyClass.READ_ONLY,
            idempotent=True,
            args_schema=[
                ToolArgSchema(
                    name="workspace_id",
                    type="string",
                    required=True,
                    description="Company Brain workspace identifier.",
                ),
                ToolArgSchema(
                    name="limit",
                    type="integer",
                    required=False,
                    default=50,
                    description="Maximum decisions to return.",
                ),
            ],
            requires_permission=[],
            allowlisted_agents=["*"],
        ),
        fn=company_brain_list_decisions,
    )


__all__ = [
    "company_brain_context_pack",
    "company_brain_ingest",
    "company_brain_list_decisions",
    "company_brain_list_workspaces",
    "company_brain_record_decision",
    "company_brain_search",
    "register_company_brain_tools",
]
