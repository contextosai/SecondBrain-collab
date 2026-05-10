"""Tests for brain.ontology.service.OntologyService."""

from __future__ import annotations

import pytest

from brain.ontology.service import OntologyService


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def seeded_service(tmp_path):
    db = tmp_path / "test.db"
    # run migrations so tables exist
    from brain.state import run_migrations

    run_migrations(db)
    svc = OntologyService(db, auto_seed=True)
    return svc


@pytest.fixture()
def empty_service(tmp_path):
    db = tmp_path / "test.db"
    from brain.state import run_migrations

    run_migrations(db)
    svc = OntologyService(db, auto_seed=False)
    return svc


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_auto_seed_populates_entity_types(seeded_service):
    et = seeded_service.valid_entity_types()
    assert len(et) == 21
    assert "note" in et
    assert "decision" in et


def test_auto_seed_populates_relation_types(seeded_service):
    rt = seeded_service.valid_relation_types()
    assert len(rt) == 25
    assert "derived_from" in rt


def test_empty_db_returns_empty_sets(empty_service):
    assert empty_service.valid_entity_types() == frozenset()
    assert empty_service.valid_relation_types() == frozenset()


def test_is_valid_entity_known(seeded_service):
    assert seeded_service.is_valid_entity_type("note") is True
    assert seeded_service.is_valid_entity_type("project") is True


def test_is_valid_entity_unknown(seeded_service):
    assert seeded_service.is_valid_entity_type("Doc") is False
    assert seeded_service.is_valid_entity_type("foobar") is False


def test_is_valid_relation_known_triple(seeded_service):
    # "derived_from": context_pack -> decision
    assert seeded_service.is_valid_relation("derived_from", "context_pack", "decision") is True


def test_is_valid_relation_unknown(seeded_service):
    assert seeded_service.is_valid_relation("fake_rel", "note", "decision") is False


def test_expand_query_alias_match(seeded_service):
    # "DR" is an alias for "decision" in the seeds; lowercase "dr" should match
    result = seeded_service.expand_query_terms("review the DR", max_expansions=5)
    # Should find the canonical form for "DR" which is the decision term
    assert isinstance(result, list)
    assert len(result) > 0


def test_expand_query_no_match(seeded_service):
    result = seeded_service.expand_query_terms("xyzzy quux blorp", max_expansions=5)
    assert result == []


def test_expand_query_max_expansions(seeded_service):
    # A query hitting many aliases should still be capped
    result = seeded_service.expand_query_terms(
        "SB SID COS DR CP TG OL CG",
        max_expansions=3,
    )
    assert len(result) <= 3


def test_schema_prompt_context_contains_entities(seeded_service):
    ctx = seeded_service.schema_prompt_context()
    assert "note" in ctx
    assert "decision" in ctx
    assert "Entity" in ctx


def test_entity_definitions_formatted(seeded_service):
    result = seeded_service.entity_definitions(["note", "decision"])
    assert "- note:" in result
    assert "- decision:" in result
