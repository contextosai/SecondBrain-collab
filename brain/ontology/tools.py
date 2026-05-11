"""Kernel tool functions for the ontology module.

All five functions are registered as READ_ONLY ToolSpecs so agents can
look up entities, relations, and glossary terms without needing direct
DB access.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# DB path resolution and service singleton
# ---------------------------------------------------------------------------


def _resolve_db_path() -> Path:
    env = os.environ.get("SB_DB_PATH")
    if env:
        return Path(env)
    from brain.config import get_settings

    return get_settings().paths.db_path


def _get_service():  # -> OntologyService | None
    try:
        from brain.ontology.service import OntologyService

        db = _resolve_db_path()
        return OntologyService(db, auto_seed=False)
    except Exception as exc:
        logger.debug("ontology service unavailable: %s", exc)
        return None


# ---------------------------------------------------------------------------
# Tool functions
# ---------------------------------------------------------------------------


def ontology_list_entities() -> dict[str, Any]:
    """List all active entity types from the ontology registry."""
    svc = _get_service()
    if svc is None:
        return {"entities": [], "error": "ontology service unavailable"}
    try:
        from brain.ontology.registry import OntologyRegistry

        reg = OntologyRegistry(svc.db_path)
        rows = reg.list_entities()
        active = [r for r in rows if r.get("status", "active") == "active"]
        return {"entities": active, "count": len(active)}
    except Exception as exc:
        logger.debug("ontology_list_entities error: %s", exc)
        return {"entities": [], "error": str(exc)}


def ontology_list_relations() -> dict[str, Any]:
    """List all active relation types from the ontology registry."""
    svc = _get_service()
    if svc is None:
        return {"relations": [], "error": "ontology service unavailable"}
    try:
        from brain.ontology.registry import OntologyRegistry

        reg = OntologyRegistry(svc.db_path)
        rows = reg.list_relations()
        active = [r for r in rows if r.get("status", "active") == "active"]
        return {"relations": active, "count": len(active)}
    except Exception as exc:
        logger.debug("ontology_list_relations error: %s", exc)
        return {"relations": [], "error": str(exc)}


def glossary_lookup(canonical_id: str) -> dict[str, Any]:
    """Look up a glossary term by canonical_id."""
    svc = _get_service()
    if svc is None:
        return {"error": "ontology service unavailable", "canonical_id": canonical_id}
    try:
        from brain.ontology.registry import GlossaryRegistry

        glos = GlossaryRegistry(svc.db_path)
        row = glos.get_term(canonical_id)
        if row is None:
            return {"error": f"term not found: {canonical_id}", "canonical_id": canonical_id}
        # parse aliases_json for convenience
        raw = row.get("aliases_json", "[]")
        try:
            row["aliases"] = json.loads(raw) if isinstance(raw, str) else raw
        except Exception:
            row["aliases"] = []
        return row
    except Exception as exc:
        logger.debug("glossary_lookup error: %s", exc)
        return {"error": str(exc), "canonical_id": canonical_id}


def glossary_search(query: str, limit: int = 10) -> dict[str, Any]:
    """Search glossary terms by keyword."""
    svc = _get_service()
    if svc is None:
        return {"results": [], "error": "ontology service unavailable"}
    try:
        from brain.ontology.registry import GlossaryRegistry

        glos = GlossaryRegistry(svc.db_path)
        rows = glos.search(query, limit=limit)
        return {"results": rows, "count": len(rows)}
    except Exception as exc:
        logger.debug("glossary_search error: %s", exc)
        return {"results": [], "error": str(exc)}


def ontology_entity_relations(entity_type: str) -> dict[str, Any]:
    """Return all relations involving a given entity type."""
    svc = _get_service()
    if svc is None:
        return {"relations": [], "error": "ontology service unavailable"}
    try:
        if not svc.is_valid_entity_type(entity_type):
            return {"error": f"unknown entity_type: {entity_type}", "entity_type": entity_type}
        from brain.ontology.registry import OntologyRegistry

        reg = OntologyRegistry(svc.db_path)
        rows = reg.relations_for(entity_type)
        return {"entity_type": entity_type, "relations": rows, "count": len(rows)}
    except Exception as exc:
        logger.debug("ontology_entity_relations error: %s", exc)
        return {"relations": [], "error": str(exc)}


# ---------------------------------------------------------------------------
# Registration helper
# ---------------------------------------------------------------------------


def register_ontology_tools(registry: Any) -> None:  # registry: ToolRegistry
    """Register all 5 ontology tool specs into *registry*."""
    from brain.kernel.contracts import SafetyClass, ToolArgSchema, ToolSpec

    registry.register(
        ToolSpec(
            tool_id="ontology.list-entities",
            name="Ontology List Entities",
            description="List all active entity types in the ontology registry.",
            safety_class=SafetyClass.READ_ONLY,
            idempotent=True,
            args_schema=[],
            requires_permission=[],
            allowlisted_agents=["*"],
        ),
        fn=ontology_list_entities,
    )

    registry.register(
        ToolSpec(
            tool_id="ontology.list-relations",
            name="Ontology List Relations",
            description="List all active relation types in the ontology registry.",
            safety_class=SafetyClass.READ_ONLY,
            idempotent=True,
            args_schema=[],
            requires_permission=[],
            allowlisted_agents=["*"],
        ),
        fn=ontology_list_relations,
    )

    registry.register(
        ToolSpec(
            tool_id="ontology.glossary-lookup",
            name="Glossary Lookup",
            description="Look up a glossary term by its canonical_id.",
            safety_class=SafetyClass.READ_ONLY,
            idempotent=True,
            args_schema=[
                ToolArgSchema(
                    name="canonical_id",
                    type="string",
                    required=True,
                    description="The canonical identifier of the glossary term.",
                ),
            ],
            requires_permission=[],
            allowlisted_agents=["*"],
        ),
        fn=glossary_lookup,
    )

    registry.register(
        ToolSpec(
            tool_id="ontology.glossary-search",
            name="Glossary Search",
            description="Search glossary terms by keyword.",
            safety_class=SafetyClass.READ_ONLY,
            idempotent=True,
            args_schema=[
                ToolArgSchema(
                    name="query",
                    type="string",
                    required=True,
                    description="Keyword to search for in glossary terms and aliases.",
                ),
                ToolArgSchema(
                    name="limit",
                    type="integer",
                    required=False,
                    description="Maximum number of results to return.",
                    default=10,
                ),
            ],
            requires_permission=[],
            allowlisted_agents=["*"],
        ),
        fn=glossary_search,
    )

    registry.register(
        ToolSpec(
            tool_id="ontology.entity-relations",
            name="Ontology Entity Relations",
            description="Return all relations involving a given entity type.",
            safety_class=SafetyClass.READ_ONLY,
            idempotent=True,
            args_schema=[
                ToolArgSchema(
                    name="entity_type",
                    type="string",
                    required=True,
                    description="The entity type to look up relations for.",
                ),
            ],
            requires_permission=[],
            allowlisted_agents=["*"],
        ),
        fn=ontology_entity_relations,
    )
