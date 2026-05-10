"""Tests for the knowledge assimilation lifecycle store."""

from __future__ import annotations

from brain.db.migrator import run_migrations
from brain.knowledge import KnowledgeAssimilationStore, score_knowledge_maturity
from brain.knowledge.manan import build_manan_record
from brain.knowledge.nididhyasan import build_nididhyasan_record
from brain.knowledge.shravan import build_shravan_record


def test_assimilation_store_round_trips_lifecycle(tmp_path) -> None:
    db_path = tmp_path / "state.db"
    run_migrations(db_path)
    store = KnowledgeAssimilationStore(db_path)

    shravan = store.save_shravan(
        build_shravan_record(
            raw_content="Knowledge should be heard, reflected on, and practiced.",
            source_type="scripture_reference",
            source_title="Brihadaranyaka Upanishad 2.4.5",
            authority_level="primary",
            source_lineage="upanishadic",
            trust_score=0.95,
            relevance_score=0.9,
        )
    )
    manan = store.save_manan(build_manan_record(shravan))
    nididhyasan = store.save_nididhyasan(
        build_nididhyasan_record(manan, implementation_type="rule")
    )

    assert store.get_shravan(shravan.shravan_id).source.authority_level.value == "primary"
    assert store.latest_manan_for_shravan(shravan.shravan_id).manan_id == manan.manan_id
    assert (
        store.latest_nididhyasan_for_manan(manan.manan_id).nididhyasan_id
        == nididhyasan.nididhyasan_id
    )

    maturity = store.maturity_for_shravan(shravan.shravan_id)
    assert maturity is not None
    assert maturity.nididhyasan_score > 0.0


def test_maturity_distinguishes_heard_reflected_and_practiced() -> None:
    shravan = build_shravan_record(
        raw_content="No raw capture should go directly into durable memory.",
        source_type="design_note",
        source_title="Memory lifecycle note",
        trust_score=0.8,
        relevance_score=0.9,
    )
    heard = score_knowledge_maturity(shravan)
    assert heard.memory_type == "Heard Memory"

    manan = build_manan_record(shravan)
    reflected = score_knowledge_maturity(shravan, manan)
    assert reflected.memory_type == "Reflected Memory"

    nididhyasan = build_nididhyasan_record(manan, implementation_type="rule")
    practiced = score_knowledge_maturity(shravan, manan, nididhyasan)
    assert practiced.nididhyasan_score > 0.0


def test_context_compiler_includes_assimilation_records(tmp_path) -> None:
    db_path = tmp_path / "state.db"
    run_migrations(db_path)
    store = KnowledgeAssimilationStore(db_path)
    shravan = store.save_shravan(
        build_shravan_record(
            raw_content="Durable memory should favor practiced knowledge.",
            source_type="design_note",
            source_title="Knowledge maturity principle",
            authority_level="primary",
            trust_score=0.9,
            relevance_score=1.0,
        )
    )
    manan = store.save_manan(build_manan_record(shravan))
    store.save_nididhyasan(build_nididhyasan_record(manan, implementation_type="rule"))

    from brain.context import ContextCompiler

    compiler = ContextCompiler(db_path=db_path, repo_root=tmp_path)
    items = compiler.compile_items()
    assimilation_items = [item for item in items if item.type == "knowledge_assimilation"]

    assert assimilation_items
    item = assimilation_items[0]
    assert item.layer.value == "MEMORY"
    assert item.metadata["shravan_id"] == shravan.shravan_id
    assert item.metadata["maturity"]["nididhyasan_score"] > 0.0
