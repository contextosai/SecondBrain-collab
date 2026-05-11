"""People graph tools for agent-facing identity and ownership resolution."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from brain.graph import PeopleGraphService

if TYPE_CHECKING:
    from brain.agent.tools import AgentToolRegistry


def register_people_tools(registry: "AgentToolRegistry") -> None:
    from brain.agent.tools import ToolSpec

    registry.tools["people_search"] = ToolSpec(
        name="people_search",
        description="Search the canonical local people graph by name, email, alias, or linked task/project text.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
            },
            "required": ["query"],
        },
        fn=lambda args: _people_search(registry, args),
    )
    registry.tools["people_get"] = ToolSpec(
        name="people_get",
        description="Return one canonical person with aliases, emails, provenance, and linked artifacts.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "person_id": {"type": "string"},
            },
            "required": ["person_id"],
        },
        fn=lambda args: _people_get(registry, args),
    )
    registry.tools["people_neighbors"] = ToolSpec(
        name="people_neighbors",
        description="Return adjacent people, projects, meetings, and tasks for a canonical person.",
        parameters={
            "type": "object",
            "properties": {
                "person_id": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "required": ["person_id"],
        },
        fn=lambda args: _people_neighbors(registry, args),
    )
    registry.tools["people_resolve_owner"] = ToolSpec(
        name="people_resolve_owner",
        description="Resolve a free-form owner or assignee string to a canonical person_id with confidence.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "owner": {"type": "string"},
                "create_stub": {"type": "boolean"},
                "source_ref": {"type": "string"},
            },
            "required": ["owner"],
        },
        fn=lambda args: _people_resolve_owner(registry, args),
    )
    registry.tools["people_relationships"] = ToolSpec(
        name="people_relationships",
        description="Return typed relationships recorded for one canonical person.",
        parameters={
            "type": "object",
            "properties": {
                "person_id": {"type": "string"},
                "relationship_type": {"type": "string"},
                "to_entity_type": {"type": "string"},
                "source_kind": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "required": ["person_id"],
        },
        fn=lambda args: _people_relationships(registry, args),
    )
    registry.tools["people_observations"] = ToolSpec(
        name="people_observations",
        description="Return typed observations recorded for one canonical person.",
        parameters={
            "type": "object",
            "properties": {
                "person_id": {"type": "string"},
                "observation_type": {"type": "string"},
                "source_kind": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "required": ["person_id"],
        },
        fn=lambda args: _people_observations(registry, args),
    )
    registry.tools["people_candidates"] = ToolSpec(
        name="people_candidates",
        description="Return open or filtered merge candidates from the typed people identity layer.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "status": {"type": "string"},
                "candidate_kind": {"type": "string"},
                "source_kind": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            },
        },
        fn=lambda args: _people_candidates(registry, args),
    )
    registry.tools["people_decide_candidate"] = ToolSpec(
        name="people_decide_candidate",
        description="Review one merge candidate by marking it approved, rejected, or open.",
        parameters={
            "type": "object",
            "properties": {
                "candidate_id": {"type": "string"},
                "decision": {"type": "string"},
                "matched_person_id": {"type": "string"},
                "decision_notes": {"type": "string"},
                "decided_by": {"type": "string"},
            },
            "required": ["candidate_id", "decision"],
        },
        fn=lambda args: _people_decide_candidate(registry, args),
    )
    registry.tools["people_upsert"] = ToolSpec(
        name="people_upsert",
        description="Create or correct a canonical person node with optional aliases, email, and phones.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "display_name": {"type": "string"},
                "email": {"type": "string"},
                "aliases": {"type": "array", "items": {"type": "string"}},
                "phones": {"type": "array", "items": {"type": "string"}},
                "source_ref": {"type": "string"},
            },
            "required": ["display_name"],
        },
        fn=lambda args: _people_upsert(registry, args),
    )
    registry._write_tools.add("people_upsert")
    registry._write_tools.add("people_decide_candidate")


def _service(registry: "AgentToolRegistry") -> PeopleGraphService:
    return PeopleGraphService(registry.settings.paths.db_path)


def _people_search(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    query = str(arguments.get("query", "")).strip()
    if not query:
        return {"error": "query is required"}
    limit = int(arguments.get("limit") or 10)
    return {"results": _service(registry).people_search(query, limit=limit)}


def _people_get(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    person_id = str(arguments.get("person_id", "")).strip()
    if not person_id:
        return {"error": "person_id is required"}
    person = _service(registry).people_get(person_id)
    if person is None:
        return {"error": f"Unknown person_id: {person_id}"}
    return person


def _people_neighbors(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    person_id = str(arguments.get("person_id", "")).strip()
    if not person_id:
        return {"error": "person_id is required"}
    limit = int(arguments.get("limit") or 25)
    return _service(registry).people_neighbors(person_id, limit=limit)


def _people_resolve_owner(
    registry: "AgentToolRegistry", arguments: dict[str, Any]
) -> dict[str, Any]:
    owner = str(arguments.get("owner", "")).strip()
    if not owner:
        return {"error": "owner is required"}
    create_stub = bool(arguments.get("create_stub"))
    source_ref = str(arguments.get("source_ref", "")).strip() or None
    resolution = _service(registry).resolve_owner(
        owner,
        source_kind="tool.people_resolve_owner",
        source_ref=source_ref,
        create_stub=create_stub,
    )
    return resolution.to_dict()


def _people_relationships(
    registry: "AgentToolRegistry", arguments: dict[str, Any]
) -> dict[str, Any]:
    person_id = str(arguments.get("person_id", "")).strip()
    if not person_id:
        return {"error": "person_id is required"}
    relationship_type = str(arguments.get("relationship_type", "")).strip() or None
    to_entity_type = str(arguments.get("to_entity_type", "")).strip() or None
    source_kind = str(arguments.get("source_kind", "")).strip() or None
    limit = int(arguments.get("limit") or 50)
    return _service(registry).people_relationships(
        person_id,
        relationship_type=relationship_type,
        to_entity_type=to_entity_type,
        source_kind=source_kind,
        limit=limit,
    )


def _people_observations(
    registry: "AgentToolRegistry", arguments: dict[str, Any]
) -> dict[str, Any]:
    person_id = str(arguments.get("person_id", "")).strip()
    if not person_id:
        return {"error": "person_id is required"}
    observation_type = str(arguments.get("observation_type", "")).strip() or None
    source_kind = str(arguments.get("source_kind", "")).strip() or None
    limit = int(arguments.get("limit") or 50)
    return _service(registry).people_observations(
        person_id,
        observation_type=observation_type,
        source_kind=source_kind,
        limit=limit,
    )


def _people_candidates(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    status = str(arguments.get("status", "")).strip() or None
    candidate_kind = str(arguments.get("candidate_kind", "")).strip() or None
    source_kind = str(arguments.get("source_kind", "")).strip() or None
    limit = int(arguments.get("limit") or 50)
    return _service(registry).people_candidates(
        status=status,
        candidate_kind=candidate_kind,
        source_kind=source_kind,
        limit=limit,
    )


def _people_decide_candidate(
    registry: "AgentToolRegistry", arguments: dict[str, Any]
) -> dict[str, Any]:
    candidate_id = str(arguments.get("candidate_id", "")).strip()
    if not candidate_id:
        return {"error": "candidate_id is required"}
    decision = str(arguments.get("decision", "")).strip()
    if not decision:
        return {"error": "decision is required"}
    matched_person_id = str(arguments.get("matched_person_id", "")).strip() or None
    decision_notes = str(arguments.get("decision_notes", "")).strip() or None
    decided_by = str(arguments.get("decided_by", "")).strip() or None
    return _service(registry).people_candidate_decide(
        candidate_id,
        decision=decision,
        matched_person_id=matched_person_id,
        decision_notes=decision_notes,
        decided_by=decided_by,
    )


def _people_upsert(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    display_name = str(arguments.get("display_name", "")).strip()
    if not display_name:
        return {"error": "display_name is required"}
    aliases = [str(value) for value in (arguments.get("aliases") or []) if str(value).strip()]
    phones = [str(value) for value in (arguments.get("phones") or []) if str(value).strip()]
    source_ref = str(arguments.get("source_ref", "")).strip() or None
    return _service(registry).people_upsert(
        display_name=display_name,
        email=str(arguments.get("email", "")).strip() or None,
        aliases=aliases,
        phones=phones,
        source_kind="tool.people_upsert",
        source_ref=source_ref,
        source_confidence=1.0,
    )
