"""Tests for semantic identity, registries, and governance foundations."""

from pathlib import Path

from brain.identity import (
    EntityRegistry,
    LineageStore,
    RegistryRecord,
    generate_semantic_id,
    is_valid_semantic_id,
    parse_semantic_id,
)
from brain.ontology import (
    ENTITY_SEEDS,
    GLOSSARY_SEEDS,
    RELATION_SEEDS,
    GlossaryRegistry,
    OntologyRegistry,
    SchemaRegistry,
)
from brain.security import ConsentStore, redact_text
from brain.state import run_migrations


def _db_path(test_env) -> Path:
    db = Path(test_env["state"]) / "events.db"
    run_migrations(db)
    return db


def test_semantic_id_roundtrip():
    sid = generate_semantic_id("contextos", "decision", "Choose SQLite", version=1)
    assert is_valid_semantic_id(sid)
    parsed = parse_semantic_id(sid)
    assert parsed.namespace == "contextos"
    assert parsed.entity_type == "decision"
    assert parsed.version == 1


def test_entity_registry_and_lineage(test_env):
    db = _db_path(test_env)
    registry = EntityRegistry(db)
    lineage = LineageStore(db)

    sid_a = generate_semantic_id("contextos", "decision", "Choose SQLite")
    sid_b = generate_semantic_id("contextos", "context_pack", "Sprint planning pack")

    registry.upsert(
        RegistryRecord(semantic_id=sid_a, internal_type="decision", internal_id="dec_1")
    )
    registry.upsert(
        RegistryRecord(semantic_id=sid_b, internal_type="context_pack", internal_id="cp_1")
    )

    row = registry.get(sid_a)
    assert row is not None
    assert row["internal_id"] == "dec_1"

    link_id = lineage.link(sid_b, sid_a, "derived_from")
    assert link_id.startswith("lnk_")
    neighbors = lineage.neighbors(sid_b)
    assert neighbors


def test_ontology_schema_glossary_and_consent(test_env):
    db = _db_path(test_env)
    ontology = OntologyRegistry(db)
    glossary = GlossaryRegistry(db)
    schemas = SchemaRegistry(db)
    consent = ConsentStore(db)

    ontology.upsert_entity("decision", "Decision artifact", {"fields": ["title"]})
    ontology.upsert_relation("derived_from", "context_pack", "decision", "lineage")
    entities = ontology.list_entities()
    assert any(e["entity_type"] == "decision" for e in entities)

    glossary.upsert_term(
        "decision.choose_sqlite", "Choose SQLite", ["sqlite decision"], "Use sqlite"
    )
    terms = glossary.search("SQLite")
    assert terms

    schema_id = schemas.register(
        "events.core", 1, {"type": "object", "properties": {"event_type": {"type": "string"}}}
    )
    row = schemas.get(schema_id)
    assert row is not None

    consent_id = consent.set_consent("session-1", "ingest", True)
    assert consent_id.startswith("cns_")
    assert consent.has_grant("session-1", "ingest")

    redacted = redact_text("email me at test@example.com and key sk-1234567890abcdef")
    assert "test@example.com" not in redacted
    assert "sk-1234567890abcdef" not in redacted


def test_ontology_get_entity_and_relations_for(test_env):
    db = _db_path(test_env)
    ontology = OntologyRegistry(db)

    ontology.upsert_entity("note", "A note", {"fields": ["title"]})
    ontology.upsert_entity("open_loop", "Open loop")
    ontology.upsert_relation("raises", "note", "open_loop", "Note raises open loop")

    entity = ontology.get_entity("note")
    assert entity is not None
    assert entity["entity_type"] == "note"

    assert ontology.get_entity("nonexistent") is None

    rels = ontology.relations_for("note")
    assert len(rels) == 1
    assert rels[0]["relation_type"] == "raises"

    rel = ontology.get_relation("raises")
    assert rel is not None
    assert rel["from_entity_type"] == "note"


def test_glossary_list_and_get(test_env):
    db = _db_path(test_env)
    glossary = GlossaryRegistry(db)

    glossary.upsert_term("ctx_pack", "Context Pack", ["CP"], "Versioned context")
    glossary.upsert_term("decision", "Decision", ["DR"], "A recorded choice")

    terms = glossary.list_terms()
    assert len(terms) >= 2
    assert any(t["canonical_id"] == "ctx_pack" for t in terms)

    term = glossary.get_term("ctx_pack")
    assert term is not None
    assert term["term"] == "Context Pack"

    assert glossary.get_term("nonexistent") is None


def test_schema_list(test_env):
    db = _db_path(test_env)
    schemas = SchemaRegistry(db)

    schemas.register("events.core", 1, {"type": "object"})
    schemas.register("events.core", 2, {"type": "object", "v": 2})
    schemas.register("events.action", 1, {"type": "object"})

    all_schemas = schemas.list_schemas()
    assert len(all_schemas) >= 3

    core_only = schemas.list_schemas(namespace="events.core")
    assert len(core_only) == 2
    assert all(s["namespace"] == "events.core" for s in core_only)


def test_seed_data_completeness():
    """Verify seed data is well-formed and cross-referenced."""
    entity_types = {e["entity_type"] for e in ENTITY_SEEDS}

    assert len(entity_types) == len(ENTITY_SEEDS), "Duplicate entity types in seeds"
    assert len(ENTITY_SEEDS) >= 15, f"Expected at least 15 entity types, got {len(ENTITY_SEEDS)}"
    assert len(RELATION_SEEDS) >= 15, f"Expected at least 15 relations, got {len(RELATION_SEEDS)}"
    assert len(GLOSSARY_SEEDS) >= 25, (
        f"Expected at least 25 glossary terms, got {len(GLOSSARY_SEEDS)}"
    )

    for r in RELATION_SEEDS:
        assert r["from_entity_type"] in entity_types, (
            f"Relation '{r['relation_type']}' references unknown from_entity_type '{r['from_entity_type']}'"  # noqa: E501
        )
        assert r["to_entity_type"] in entity_types, (
            f"Relation '{r['relation_type']}' references unknown to_entity_type '{r['to_entity_type']}'"  # noqa: E501
        )

    canonical_ids = [g["canonical_id"] for g in GLOSSARY_SEEDS]
    assert len(set(canonical_ids)) == len(canonical_ids), (
        "Duplicate canonical_ids in glossary seeds"
    )

    for g in GLOSSARY_SEEDS:
        assert g["term"], f"Glossary term '{g['canonical_id']}' has empty term"
        assert g["definition"], f"Glossary term '{g['canonical_id']}' has empty definition"


def test_ontology_full_seed(test_env):
    """Seed all data and verify it round-trips through the database."""
    db = _db_path(test_env)
    ontology = OntologyRegistry(db)
    glossary = GlossaryRegistry(db)

    for e in ENTITY_SEEDS:
        ontology.upsert_entity(e["entity_type"], e["description"], e.get("attributes"))
    for r in RELATION_SEEDS:
        ontology.upsert_relation(
            r["relation_type"], r["from_entity_type"], r["to_entity_type"], r["description"]
        )
    for g in GLOSSARY_SEEDS:
        glossary.upsert_term(
            g["canonical_id"], g["term"], g.get("aliases", []), g.get("definition", "")
        )

    entities = ontology.list_entities()
    assert len(entities) == len(ENTITY_SEEDS)

    relations = ontology.list_relations()
    assert len(relations) == len(RELATION_SEEDS)

    terms = glossary.list_terms()
    assert len(terms) == len(GLOSSARY_SEEDS)
