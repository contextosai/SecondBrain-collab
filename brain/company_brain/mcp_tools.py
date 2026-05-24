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

Tool-id convention: ``company_brain.<snake_case>`` is canonical going forward.
Legacy ``company_brain.<kebab-case>`` ids are kept as aliases for one release
so existing kernel allowlists keep working.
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


def company_brain_answer(
    workspace_id: str,
    intent: str,
    mode: str = "grounded",
    top_k: int = 5,
    max_steps: int = 6,
) -> dict[str, Any]:
    """Answer a workspace question with grounded reasoning (default) or fast lookup."""
    try:
        adapter = _adapter(workspace_id)
        result = adapter.answer(intent, mode=mode, top_k=top_k, max_steps=max_steps)
        return {
            "workspace_id": result.workspace_id,
            "intent": result.intent,
            "mode": result.mode,
            "answer": result.answer,
            "trajectory_id": result.trajectory_id,
            "steps": result.steps,
            "citations": [dict(c) for c in result.citations],
            "citation_gate": result.citation_gate,
        }
    except Exception as exc:
        logger.debug("company_brain_answer failed: %s", exc)
        return _err(str(exc), workspace_id=workspace_id, intent=intent)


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


def company_brain_get_skill(
    workspace_id: str,
    skill_id: str,
    rebuild: bool = False,
) -> dict[str, Any]:
    """Return a compiled skill file from the workspace, or report absent."""
    try:
        adapter = _adapter(workspace_id)
        skill = adapter.get_skill(skill_id, rebuild=rebuild)
        if skill is None:
            return {
                "workspace_id": workspace_id,
                "skill_id": skill_id,
                "found": False,
            }
        return {
            "workspace_id": workspace_id,
            "found": True,
            **skill,
        }
    except Exception as exc:
        logger.debug("company_brain_get_skill failed: %s", exc)
        return _err(str(exc), workspace_id=workspace_id, skill_id=skill_id)


def company_brain_run_skill(
    workspace_id: str,
    prompt: str,
    skill_id: str | None = None,
    agent_yaml_path: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    max_turns: int | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    """Execute a workspace skill via the kernel Runner."""
    try:
        adapter = _adapter(workspace_id)
        result = adapter.run_skill(
            agent_yaml_path=agent_yaml_path,
            prompt=prompt,
            skill_id=skill_id,
            provider=provider,
            model=model,
            max_turns=max_turns,
            session_id=session_id,
        )
        if hasattr(result, "model_dump"):
            payload = result.model_dump(mode="json")
        elif hasattr(result, "__dict__"):
            payload = {k: v for k, v in vars(result).items() if not k.startswith("_")}
        else:
            payload = {"result": str(result)}
        return {
            "workspace_id": workspace_id,
            "skill_id": skill_id,
            "agent_yaml_path": agent_yaml_path,
            "result": payload,
        }
    except Exception as exc:
        logger.debug("company_brain_run_skill failed: %s", exc)
        return _err(
            str(exc),
            workspace_id=workspace_id,
            skill_id=skill_id,
            agent_yaml_path=agent_yaml_path,
        )


def company_brain_validate_skill(
    workspace_id: str,
    skill_id_or_path: str,
) -> dict[str, Any]:
    """Validate a workspace skill YAML via the kernel agent loader."""
    try:
        adapter = _adapter(workspace_id)
        result = adapter.validate_skill(skill_id_or_path)
        return {"workspace_id": workspace_id, **result}
    except Exception as exc:
        logger.debug("company_brain_validate_skill failed: %s", exc)
        return _err(str(exc), workspace_id=workspace_id, target=skill_id_or_path)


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


def company_brain_record_feedback(
    workspace_id: str,
    feedback_type: str,
    context_summary: str,
    correction: str,
    session_id: str | None = None,
    turn_id: str | None = None,
    original_response: str = "",
) -> dict[str, Any]:
    """Persist a user-supplied correction or rating against the workspace."""
    try:
        adapter = _adapter(workspace_id)
        payload = adapter.record_feedback(
            feedback_type=feedback_type,
            context_summary=context_summary,
            correction=correction,
            session_id=session_id,
            turn_id=turn_id,
            original_response=original_response,
        )
        return {"workspace_id": workspace_id, "feedback": payload}
    except Exception as exc:
        logger.debug("company_brain_record_feedback failed: %s", exc)
        return _err(str(exc), workspace_id=workspace_id, feedback_type=feedback_type)


def company_brain_find_open_loops(
    workspace_id: str,
    limit: int = 50,
    include_memories: bool = True,
) -> dict[str, Any]:
    """Find pending work (TODO/OPENLOOP/GFM tasks + open_loop memories)."""
    try:
        adapter = _adapter(workspace_id)
        items = adapter.find_open_loops(limit=limit, include_memories=include_memories)
        return {
            "workspace_id": workspace_id,
            "open_loops": items,
            "count": len(items),
        }
    except Exception as exc:
        logger.debug("company_brain_find_open_loops failed: %s", exc)
        return _err(str(exc), workspace_id=workspace_id, open_loops=[])


def company_brain_resolve_entity(
    workspace_id: str,
    query: str,
    kind: str | None = None,
    limit: int = 5,
) -> dict[str, Any]:
    """Resolve a name or semantic_id to entity candidates."""
    try:
        adapter = _adapter(workspace_id)
        matches = adapter.resolve_entity(query, kind=kind, limit=limit)
        return {
            "workspace_id": workspace_id,
            "query": query,
            "matches": [
                {
                    "source": m.source,
                    "semantic_id": m.semantic_id,
                    "internal_type": m.internal_type,
                    "internal_id": m.internal_id,
                    "memory_id": m.memory_id,
                    "label": m.label,
                    "score": m.score,
                    "metadata": m.metadata,
                }
                for m in matches
            ],
        }
    except Exception as exc:
        logger.debug("company_brain_resolve_entity failed: %s", exc)
        return _err(str(exc), workspace_id=workspace_id, query=query, matches=[])


def company_brain_audit_trace(
    workspace_id: str,
    limit: int = 50,
    event_type: str | None = None,
    include_tool_calls: bool = False,
) -> dict[str, Any]:
    """Return recent Company Brain events scoped to the workspace."""
    try:
        adapter = _adapter(workspace_id)
        return adapter.audit_trace(
            limit=limit,
            event_type=event_type,
            include_tool_calls=include_tool_calls,
        )
    except Exception as exc:
        logger.debug("company_brain_audit_trace failed: %s", exc)
        return _err(str(exc), workspace_id=workspace_id, events=[], tool_calls=[])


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


# Aliases (kebab → snake) kept registered for one release so existing kernel
# allowlists don't break. They point at the same fn as the canonical id.
_LEGACY_ALIASES: dict[str, str] = {
    "company_brain.list-workspaces": "company_brain.list_workspaces",
    "company_brain.context-pack": "company_brain.context_pack",
    "company_brain.record-decision": "company_brain.record_decision",
    "company_brain.list-decisions": "company_brain.list_decisions",
}


def register_company_brain_tools(registry: Any) -> None:
    """Register Company Brain MCP tool specs into *registry*.

    Companion to :func:`brain.ontology.tools.register_ontology_tools`. All
    READ_ONLY tools default to the universal allowlist; writes
    (``ingest``, ``record_decision``, ``record_feedback``, ``run_skill``)
    run as ``LOCAL_WRITE`` so the kernel policy can require an explicit
    allowlist or approval.
    """
    from brain.kernel.contracts import SafetyClass, ToolArgSchema, ToolSpec

    # Universal arg shared by every per-workspace tool below.
    ws_arg = ToolArgSchema(
        name="workspace_id",
        type="string",
        required=True,
        description="Company Brain workspace identifier.",
    )

    specs: list[tuple[ToolSpec, Any]] = [
        (
            ToolSpec(
                tool_id="company_brain.list_workspaces",
                name="Company Brain List Workspaces",
                description="List Company Brain workspaces registered in the local state.",
                safety_class=SafetyClass.READ_ONLY,
                idempotent=True,
                args_schema=[],
                requires_permission=[],
                allowlisted_agents=["*"],
            ),
            company_brain_list_workspaces,
        ),
        (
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
                    ws_arg,
                    ToolArgSchema(
                        name="query",
                        type="string",
                        required=True,
                        description="Search query string.",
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
            company_brain_search,
        ),
        (
            ToolSpec(
                tool_id="company_brain.answer",
                name="Company Brain Answer",
                description=(
                    "Answer a workspace question with grounded reasoning "
                    "(citations) by default, or a fast top-K lookup."
                ),
                safety_class=SafetyClass.READ_ONLY,
                idempotent=True,
                args_schema=[
                    ws_arg,
                    ToolArgSchema(
                        name="intent",
                        type="string",
                        required=True,
                        description="Question or task to answer.",
                    ),
                    ToolArgSchema(
                        name="mode",
                        type="string",
                        required=False,
                        default="grounded",
                        description="'grounded' (default, cited) or 'fast' (top-K only).",
                    ),
                    ToolArgSchema(
                        name="top_k",
                        type="integer",
                        required=False,
                        default=5,
                        description="Evidence items per retrieval step.",
                    ),
                    ToolArgSchema(
                        name="max_steps",
                        type="integer",
                        required=False,
                        default=6,
                        description="Maximum grounded-loop steps.",
                    ),
                ],
                requires_permission=[],
                allowlisted_agents=["*"],
            ),
            company_brain_answer,
        ),
        (
            ToolSpec(
                tool_id="company_brain.ingest",
                name="Company Brain Ingest",
                description=(
                    "Ingest a single source unit into the shared memory + "
                    "evidence stores, stamped with the workspace id, source "
                    "authority and sensitivity tier."
                ),
                safety_class=SafetyClass.LOCAL_WRITE,
                idempotent=True,
                args_schema=[
                    ws_arg,
                    ToolArgSchema(
                        name="source_ref",
                        type="string",
                        required=True,
                        description="Stable reference (path, URL, or external id).",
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
            company_brain_ingest,
        ),
        (
            ToolSpec(
                tool_id="company_brain.context_pack",
                name="Company Brain Context Pack",
                description=(
                    "Build a task-aware ContextPackV2 scoped to a Company "
                    "Brain workspace, with durable facts, evidence, decisions "
                    "and conflict detection."
                ),
                safety_class=SafetyClass.READ_ONLY,
                idempotent=True,
                args_schema=[
                    ws_arg,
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
            company_brain_context_pack,
        ),
        (
            ToolSpec(
                tool_id="company_brain.get_skill",
                name="Company Brain Get Skill",
                description=(
                    "Return a compiled SKILL.md / agent.yaml for the "
                    "workspace, optionally rebuilding from baseline."
                ),
                safety_class=SafetyClass.READ_ONLY,
                idempotent=True,
                args_schema=[
                    ws_arg,
                    ToolArgSchema(
                        name="skill_id",
                        type="string",
                        required=True,
                        description="Compiled skill identifier (matches compile output).",
                    ),
                    ToolArgSchema(
                        name="rebuild",
                        type="boolean",
                        required=False,
                        default=False,
                        description="Regenerate SKILL.md from the latest baseline.",
                    ),
                ],
                requires_permission=[],
                allowlisted_agents=["*"],
            ),
            company_brain_get_skill,
        ),
        (
            ToolSpec(
                tool_id="company_brain.run_skill",
                name="Company Brain Run Skill",
                description=(
                    "Execute a workspace skill via the kernel Runner. "
                    "Provide either skill_id (resolved through get_skill) or "
                    "an explicit agent_yaml_path."
                ),
                safety_class=SafetyClass.LOCAL_WRITE,
                idempotent=False,
                args_schema=[
                    ws_arg,
                    ToolArgSchema(
                        name="prompt",
                        type="string",
                        required=True,
                        description="Prompt handed to the kernel agent.",
                    ),
                    ToolArgSchema(
                        name="skill_id",
                        type="string",
                        required=False,
                        description="Workspace skill id (preferred).",
                    ),
                    ToolArgSchema(
                        name="agent_yaml_path",
                        type="string",
                        required=False,
                        description="Direct path to an agent YAML.",
                    ),
                    ToolArgSchema(
                        name="provider",
                        type="string",
                        required=False,
                        description="Override the LLM provider (anthropic, openai, …).",
                    ),
                    ToolArgSchema(
                        name="model",
                        type="string",
                        required=False,
                        description="Override the model id.",
                    ),
                    ToolArgSchema(
                        name="max_turns",
                        type="integer",
                        required=False,
                        default=12,
                        description="Maximum kernel turns.",
                    ),
                    ToolArgSchema(
                        name="session_id",
                        type="string",
                        required=False,
                        description="Session id for memory continuity.",
                    ),
                ],
                requires_permission=["company_brain.run_skill"],
                allowlisted_agents=["*"],
            ),
            company_brain_run_skill,
        ),
        (
            ToolSpec(
                tool_id="company_brain.validate_skill",
                name="Company Brain Validate Skill",
                description=(
                    "Validate a workspace skill YAML via the kernel agent "
                    "loader. Returns ok/errors, entry agent and graph names."
                ),
                safety_class=SafetyClass.READ_ONLY,
                idempotent=True,
                args_schema=[
                    ws_arg,
                    ToolArgSchema(
                        name="skill_id_or_path",
                        type="string",
                        required=True,
                        description="Skill id or filesystem path to YAML.",
                    ),
                ],
                requires_permission=[],
                allowlisted_agents=["*"],
            ),
            company_brain_validate_skill,
        ),
        (
            ToolSpec(
                tool_id="company_brain.record_decision",
                name="Company Brain Record Decision",
                description=(
                    "Record a Company Brain decision under the canonical "
                    "company.* namespace via the shared DecisionCatalog."
                ),
                safety_class=SafetyClass.LOCAL_WRITE,
                idempotent=True,
                args_schema=[
                    ws_arg,
                    ToolArgSchema(
                        name="decision_key",
                        type="string",
                        required=True,
                        description="Dotted decision key (company.skill.execution, …).",
                    ),
                    ToolArgSchema(
                        name="title",
                        type="string",
                        required=True,
                        description="Short decision title.",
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
            company_brain_record_decision,
        ),
        (
            ToolSpec(
                tool_id="company_brain.record_feedback",
                name="Company Brain Record Feedback",
                description=(
                    "Persist a correction / rating / tip against the "
                    "workspace via the shared FeedbackStore."
                ),
                safety_class=SafetyClass.LOCAL_WRITE,
                idempotent=False,
                args_schema=[
                    ws_arg,
                    ToolArgSchema(
                        name="feedback_type",
                        type="string",
                        required=True,
                        description="'correction', 'rating' or 'tip'.",
                    ),
                    ToolArgSchema(
                        name="context_summary",
                        type="string",
                        required=True,
                        description="What the user was doing when feedback was given.",
                    ),
                    ToolArgSchema(
                        name="correction",
                        type="string",
                        required=True,
                        description="The feedback text.",
                    ),
                    ToolArgSchema(
                        name="session_id",
                        type="string",
                        required=False,
                        description="Session id this feedback belongs to.",
                    ),
                    ToolArgSchema(
                        name="turn_id",
                        type="string",
                        required=False,
                        description="Turn id within the session.",
                    ),
                    ToolArgSchema(
                        name="original_response",
                        type="string",
                        required=False,
                        default="",
                        description="The response being corrected.",
                    ),
                ],
                requires_permission=[],
                allowlisted_agents=["*"],
            ),
            company_brain_record_feedback,
        ),
        (
            ToolSpec(
                tool_id="company_brain.find_open_loops",
                name="Company Brain Find Open Loops",
                description=(
                    "List pending work in the workspace: TODO/OPENLOOP/GFM "
                    "tasks from vault markdown plus open_loop memories."
                ),
                safety_class=SafetyClass.READ_ONLY,
                idempotent=True,
                args_schema=[
                    ws_arg,
                    ToolArgSchema(
                        name="limit",
                        type="integer",
                        required=False,
                        default=50,
                        description="Maximum open-loop items to return.",
                    ),
                    ToolArgSchema(
                        name="include_memories",
                        type="boolean",
                        required=False,
                        default=True,
                        description="Also include LTM rows with category=open_loop.",
                    ),
                ],
                requires_permission=[],
                allowlisted_agents=["*"],
            ),
            company_brain_find_open_loops,
        ),
        (
            ToolSpec(
                tool_id="company_brain.resolve_entity",
                name="Company Brain Resolve Entity",
                description=(
                    "Resolve a name or semantic_id to entity candidates: "
                    "EntityRegistry first, then workspace memory scan."
                ),
                safety_class=SafetyClass.READ_ONLY,
                idempotent=True,
                args_schema=[
                    ws_arg,
                    ToolArgSchema(
                        name="query",
                        type="string",
                        required=True,
                        description="Entity name or semantic_id.",
                    ),
                    ToolArgSchema(
                        name="kind",
                        type="string",
                        required=False,
                        description="Optional entity_kind filter (project, person, repo, …).",
                    ),
                    ToolArgSchema(
                        name="limit",
                        type="integer",
                        required=False,
                        default=5,
                        description="Maximum candidates to return.",
                    ),
                ],
                requires_permission=[],
                allowlisted_agents=["*"],
            ),
            company_brain_resolve_entity,
        ),
        (
            ToolSpec(
                tool_id="company_brain.audit_trace",
                name="Company Brain Audit Trace",
                description=(
                    "Return recent Company Brain events for the workspace "
                    "from the shared EventLog (and optionally tool calls)."
                ),
                safety_class=SafetyClass.READ_ONLY,
                idempotent=True,
                args_schema=[
                    ws_arg,
                    ToolArgSchema(
                        name="limit",
                        type="integer",
                        required=False,
                        default=50,
                        description="Maximum events to return.",
                    ),
                    ToolArgSchema(
                        name="event_type",
                        type="string",
                        required=False,
                        description="Exact event_type filter (company_brain.ingest, …).",
                    ),
                    ToolArgSchema(
                        name="include_tool_calls",
                        type="boolean",
                        required=False,
                        default=False,
                        description="Also include tool_calls rows for the workspace.",
                    ),
                ],
                requires_permission=[],
                allowlisted_agents=["*"],
            ),
            company_brain_audit_trace,
        ),
        (
            ToolSpec(
                tool_id="company_brain.list_decisions",
                name="Company Brain List Decisions",
                description="List recent decisions recorded for the workspace.",
                safety_class=SafetyClass.READ_ONLY,
                idempotent=True,
                args_schema=[
                    ws_arg,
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
            company_brain_list_decisions,
        ),
    ]

    canonical_fns: dict[str, Any] = {}
    for spec, fn in specs:
        registry.register(spec, fn=fn)
        canonical_fns[spec.tool_id] = fn

    # Re-register legacy kebab ids pointing at the same fn so older
    # allowlists keep working until the next breaking-change window.
    for legacy_id, canonical_id in _LEGACY_ALIASES.items():
        fn = canonical_fns.get(canonical_id)
        if fn is None:  # pragma: no cover - defensive
            continue
        try:
            registry.register(
                ToolSpec(
                    tool_id=legacy_id,
                    name=f"[alias] {canonical_id}",
                    description=f"Deprecated alias for {canonical_id}.",
                    safety_class=SafetyClass.READ_ONLY,
                    idempotent=True,
                    args_schema=[],
                    requires_permission=[],
                    allowlisted_agents=["*"],
                ),
                fn=fn,
            )
        except Exception as exc:  # pragma: no cover - alias collision tolerated
            logger.debug("alias %s skipped: %s", legacy_id, exc)


__all__ = [
    "company_brain_answer",
    "company_brain_audit_trace",
    "company_brain_context_pack",
    "company_brain_find_open_loops",
    "company_brain_get_skill",
    "company_brain_ingest",
    "company_brain_list_decisions",
    "company_brain_list_workspaces",
    "company_brain_record_decision",
    "company_brain_record_feedback",
    "company_brain_resolve_entity",
    "company_brain_run_skill",
    "company_brain_search",
    "company_brain_validate_skill",
    "register_company_brain_tools",
]
