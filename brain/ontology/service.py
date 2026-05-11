"""Unified OntologyService — cached, high-level façade over the three registries."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from brain.db.topology import StateDatabase, resolve_db_path
from brain.ontology.registry import GlossaryRegistry, OntologyRegistry
from brain.ontology.seeds import ENTITY_SEEDS, GLOSSARY_SEEDS, RELATION_SEEDS

logger = logging.getLogger(__name__)


class OntologyService:
    """Single entry-point for ontology queries with lazy-loaded caches."""

    def __init__(self, db_path: Path, *, auto_seed: bool = False) -> None:
        self.db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)
        self._ont = OntologyRegistry(self.db_path)
        self._glos = GlossaryRegistry(self.db_path)

        self._entity_types_cache: frozenset[str] | None = None
        self._relation_types_cache: frozenset[str] | None = None
        # (rel_type, from_type, to_type) -> bool
        self._relation_triple_cache: dict[tuple[str, str, str], bool] = {}
        # lowercase alias -> canonical term
        self._alias_map_cache: dict[str, str] | None = None

        if auto_seed:
            self._seed()

    # ------------------------------------------------------------------
    # Seeding
    # ------------------------------------------------------------------

    def _seed(self) -> None:
        for e in ENTITY_SEEDS:
            self._ont.upsert_entity(e["entity_type"], e["description"], e.get("attributes"))
        for r in RELATION_SEEDS:
            self._ont.upsert_relation(
                r["relation_type"],
                r["from_entity_type"],
                r["to_entity_type"],
                r["description"],
            )
        for g in GLOSSARY_SEEDS:
            self._glos.upsert_term(
                g["canonical_id"],
                g["term"],
                g.get("aliases", []),
                g.get("definition", ""),
            )
        self._invalidate_cache()

    def _invalidate_cache(self) -> None:
        self._entity_types_cache = None
        self._relation_types_cache = None
        self._relation_triple_cache.clear()
        self._alias_map_cache = None

    # ------------------------------------------------------------------
    # Entity / relation type sets
    # ------------------------------------------------------------------

    def valid_entity_types(self) -> frozenset[str]:
        if self._entity_types_cache is None:
            entities = self._ont.list_entities()
            self._entity_types_cache = frozenset(
                e["entity_type"] for e in entities if e.get("status", "active") == "active"
            )
        return self._entity_types_cache

    def valid_relation_types(self) -> frozenset[str]:
        if self._relation_types_cache is None:
            relations = self._ont.list_relations()
            self._relation_types_cache = frozenset(
                r["relation_type"] for r in relations if r.get("status", "active") == "active"
            )
            # pre-warm triple cache
            for r in relations:
                if r.get("status", "active") == "active":
                    key = (r["relation_type"], r["from_entity_type"], r["to_entity_type"])
                    self._relation_triple_cache[key] = True
        return self._relation_types_cache

    def is_valid_entity_type(self, entity_type: str) -> bool:
        return entity_type in self.valid_entity_types()

    def is_valid_relation(self, rel_type: str, from_type: str, to_type: str) -> bool:
        # ensure triple cache is warm
        self.valid_relation_types()
        return self._relation_triple_cache.get((rel_type, from_type, to_type), False)

    # ------------------------------------------------------------------
    # Glossary / query expansion
    # ------------------------------------------------------------------

    def _build_alias_map(self) -> dict[str, str]:
        alias_map: dict[str, str] = {}
        for row in self._glos.list_terms():
            term = row["term"]
            canonical = row.get("canonical_id", term)
            alias_map[term.lower()] = canonical
            raw_aliases = row.get("aliases_json", "[]")
            try:
                aliases: list[str] = (
                    json.loads(raw_aliases) if isinstance(raw_aliases, str) else raw_aliases
                )
            except (json.JSONDecodeError, TypeError):
                aliases = []
            for alias in aliases:
                alias_map[alias.lower()] = canonical
        return alias_map

    def expand_query_terms(self, query: str, *, max_expansions: int = 5) -> list[str]:
        """Return canonical term strings for aliases found in *query*."""
        if self._alias_map_cache is None:
            self._alias_map_cache = self._build_alias_map()

        tokens = {t.lower() for t in re.findall(r"\b\w+\b", query)}
        original_lower = query.lower()

        expansions: list[str] = []
        seen: set[str] = set()

        for alias_lower, canonical in self._alias_map_cache.items():
            if canonical in seen:
                continue
            if alias_lower in tokens and canonical.lower() not in original_lower:
                expansions.append(canonical)
                seen.add(canonical)
            if len(expansions) >= max_expansions:
                break

        return expansions

    # ------------------------------------------------------------------
    # Prompt helpers
    # ------------------------------------------------------------------

    def schema_prompt_context(self) -> str:
        entity_types = sorted(self.valid_entity_types())
        relation_rows = self._ont.list_relations()

        lines: list[str] = [
            f"## Entity Types ({len(entity_types)} active)",
            ", ".join(entity_types),
            "",
            "## Relation Types",
        ]
        for r in sorted(relation_rows, key=lambda x: x["relation_type"]):
            if r.get("status", "active") == "active":
                lines.append(
                    f"{r['from_entity_type']} --{r['relation_type']}--> {r['to_entity_type']}"
                )

        return "\n".join(lines)

    def entity_definitions(self, entity_types: list[str]) -> str:
        lines: list[str] = []
        for et in entity_types:
            entity = self._ont.get_entity(et)
            if entity:
                lines.append(f"- {et}: {entity.get('description', '')}")
        return "\n".join(lines)
