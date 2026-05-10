"""Tests for brain.ontology.tools — kernel tool functions."""

from __future__ import annotations

from unittest.mock import patch

import brain.ontology.tools as tools_module
from brain.ontology.tools import (
    ontology_list_entities,
    glossary_lookup,
    glossary_search,
    ontology_entity_relations,
    register_ontology_tools,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_db(tmp_path):
    """Create a migrated, seeded DB and return the path."""
    db = tmp_path / "test.db"
    from brain.state import run_migrations

    run_migrations(db)
    from brain.ontology.service import OntologyService

    OntologyService(db, auto_seed=True)
    return db


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_list_entities_seeded(tmp_path):
    db = _make_db(tmp_path)
    with patch.object(tools_module, "_resolve_db_path", return_value=db):
        result = ontology_list_entities()
    assert "entities" in result
    assert result["count"] == 21


def test_list_entities_unavailable_db(tmp_path):
    bad_db = tmp_path / "nonexistent" / "bad.db"
    with patch.object(tools_module, "_resolve_db_path", return_value=bad_db):
        result = ontology_list_entities()
    # Should not raise; returns graceful error or empty list
    assert "entities" in result


def test_glossary_lookup_found(tmp_path):
    db = _make_db(tmp_path)
    with patch.object(tools_module, "_resolve_db_path", return_value=db):
        result = glossary_lookup("context_pack")
    assert "error" not in result
    assert result["term"] == "Context Pack"
    assert "aliases" in result
    assert isinstance(result["aliases"], list)


def test_glossary_lookup_not_found(tmp_path):
    db = _make_db(tmp_path)
    with patch.object(tools_module, "_resolve_db_path", return_value=db):
        result = glossary_lookup("totally_unknown_term_xyz")
    assert "error" in result


def test_glossary_search_returns_results(tmp_path):
    db = _make_db(tmp_path)
    with patch.object(tools_module, "_resolve_db_path", return_value=db):
        result = glossary_search("decision")
    assert "results" in result
    assert result["count"] >= 1


def test_entity_relations_valid_type(tmp_path):
    db = _make_db(tmp_path)
    with patch.object(tools_module, "_resolve_db_path", return_value=db):
        result = ontology_entity_relations("note")
    assert result["entity_type"] == "note"
    assert result["count"] > 0
    assert "relations" in result


def test_entity_relations_invalid_type(tmp_path):
    db = _make_db(tmp_path)
    with patch.object(tools_module, "_resolve_db_path", return_value=db):
        result = ontology_entity_relations("UnknownType")
    assert "error" in result


def test_register_tools_registers_all_five(tmp_path):
    from brain.kernel.tooling.registry import ToolRegistry
    from brain.kernel.contracts import SafetyClass

    registry = ToolRegistry()
    register_ontology_tools(registry)

    expected_ids = {
        "ontology.list-entities",
        "ontology.list-relations",
        "ontology.glossary-lookup",
        "ontology.glossary-search",
        "ontology.entity-relations",
    }
    registered = set(registry.list_ids())
    assert expected_ids.issubset(registered)

    for tool_id in expected_ids:
        spec = registry.get(tool_id)
        assert spec is not None
        assert spec.safety_class == SafetyClass.READ_ONLY
