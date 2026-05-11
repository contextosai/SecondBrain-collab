"""Context Pyramid compiler and retriever tests."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from brain.context.compiler import ContextCompiler
from brain.context.models import RetrievalQuery
from brain.context.retriever import ContextRetriever
from brain.db.topology import StateDatabase, resolve_db_path
from brain.decisions import DecisionCatalog
from brain.ingest import ArtifactStore, OpenLoopItem
from brain.knowledge import FactRecord, FactRepository, WorkflowAsset, WorkflowRepository
from brain.memory import LongTermMemory, MemoryStore, content_hash
from brain.state import run_migrations


def test_context_compiler_and_retriever_are_deterministic(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    db_dir = repo_root / "state"
    db_dir.mkdir(parents=True)
    db_path = db_dir / "events.db"
    runtime_db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
    knowledge_db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)
    run_migrations(db_path)

    (repo_root / "ops" / "cards").mkdir(parents=True)
    (repo_root / "ops" / "knowledge").mkdir(parents=True)
    (repo_root / "ops" / "cards" / "dataset_card.md").write_text(
        "Orders dataset has order_id and created_at.",
        encoding="utf-8",
    )
    (repo_root / "ops" / "knowledge" / "runbook.md").write_text(
        "Always validate join keys before shipping SQL joins.",
        encoding="utf-8",
    )
    (repo_root / "app.py").write_text(
        "from pydantic import BaseModel\nclass Order(BaseModel):\n    order_id: int\n",
        encoding="utf-8",
    )

    with sqlite3.connect(str(runtime_db_path)) as conn:
        conn.execute(
            """
            INSERT INTO tool_calls (
                session_id, tool_name, tool_args_json, tool_result_json, status, latency_ms, created_at
            ) VALUES
                ('s1', 'inspect_data', '{}', '{}', 'ok', 10, datetime('now')),
                ('s1', 'validate_join_keys', '{}', '{}', 'ok', 8, datetime('now')),
                ('s2', 'inspect_data', '{}', '{}', 'ok', 7, datetime('now'))
            """  # noqa: E501
        )
        conn.commit()

    store = MemoryStore(db_path)
    store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="workflow_correction",
            content="Use created_at range filters when debugging empty result sets.",
            content_hash=content_hash(
                "Use created_at range filters when debugging empty result sets."
            ),
        ),
        dedup=True,
    )

    compiler = ContextCompiler(db_path=db_path, repo_root=repo_root, vector_store=None)
    first = compiler.compile()
    second = compiler.compile()

    assert first["count"] == second["count"]
    assert first["layers"].get("USAGE", 0) >= 1
    assert first["layers"].get("ANNOTATION", 0) >= 1
    assert first["layers"].get("CODE_ENRICHMENT", 0) >= 1
    assert first["layers"].get("INSTITUTIONAL", 0) >= 1
    assert first["layers"].get("MEMORY", 0) >= 1

    with sqlite3.connect(str(knowledge_db_path)) as conn:
        ids = [
            row[0] for row in conn.execute("SELECT id FROM context_items ORDER BY id").fetchall()
        ]
    assert ids == sorted(ids)

    retriever = ContextRetriever(db_path=db_path, vector_store=None, memory_retriever=None)
    packet_a = retriever.retrieve(
        RetrievalQuery(
            query="validate join keys", intent="workflow_step", constraints={}, time_window=None
        ),
        top_k=5,
        token_budget=300,
    )
    packet_b = retriever.retrieve(
        RetrievalQuery(
            query="validate join keys", intent="workflow_step", constraints={}, time_window=None
        ),
        top_k=5,
        token_budget=300,
    )

    assert len(packet_a.items) <= 5
    assert packet_a.used_tokens <= 300
    assert [item.id for item in packet_a.items] == [item.id for item in packet_b.items]


def test_context_compiler_emits_structured_llm_friendly_items(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    db_dir = repo_root / "state"
    db_dir.mkdir(parents=True)
    db_path = db_dir / "events.db"
    runtime_db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
    knowledge_db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)
    run_migrations(db_path)

    (repo_root / "ops" / "cards").mkdir(parents=True)
    (repo_root / "ops" / "knowledge").mkdir(parents=True)
    (repo_root / "docs").mkdir(parents=True)
    (repo_root / "ops" / "cards" / "orders.yaml").write_text(
        "title: Orders Table\n"
        "description: Canonical order facts for analytics.\n"
        "grain: one row per order\n"
        "keywords: [orders, analytics, canonical]\n",
        encoding="utf-8",
    )
    (repo_root / "docs" / "playbook.md").write_text(
        "# Query Playbook\n\n"
        "Use explicit join keys when combining tables.\n\n"
        "## Safety Checks\n\n"
        "Validate the join cardinality before aggregating.\n",
        encoding="utf-8",
    )
    (repo_root / "service.py").write_text(
        '"""Order workflow helpers."""\n\n'
        "from pydantic import BaseModel\n\n"
        "class OrderService(BaseModel):\n"
        '    """Coordinates order validation."""\n\n'
        "    def validate(self) -> bool:\n"
        "        return True\n\n"
        "def build_query() -> str:\n"
        '    """Build the reporting query."""\n'
        '    return "SELECT * FROM orders"\n',
        encoding="utf-8",
    )

    with sqlite3.connect(str(runtime_db_path)) as conn:
        conn.execute(
            """
            INSERT INTO tool_calls (
                session_id, tool_name, tool_args_json, tool_result_json, status, latency_ms, created_at
            ) VALUES
                ('s1', 'inspect_data', '{}', '{}', 'ok', 10, datetime('now')),
                ('s1', 'validate_join_keys', '{}', '{}', 'ok', 8, datetime('now')),
                ('s2', 'inspect_data', '{}', '{}', 'ok', 7, datetime('now'))
            """  # noqa: E501
        )
        conn.commit()

    compiler = ContextCompiler(db_path=db_path, repo_root=repo_root, vector_store=None)
    compiler.compile()

    with sqlite3.connect(str(knowledge_db_path)) as conn:
        rows = conn.execute("SELECT id, title, body FROM context_items ORDER BY id").fetchall()

    payload = {row[0]: {"title": row[1], "body": row[2]} for row in rows}

    usage_item = payload["usage:tool:inspect_data"]
    assert "Common companions: validate_join_keys (1)" in usage_item["body"]

    code_item = payload["code:service.py:orderservice"]
    assert code_item["title"] == "service.py:OrderService"
    assert "Kind: class" in code_item["body"]
    assert "Key methods: validate" in code_item["body"]

    institutional_item = payload["institutional:docs_playbook.md:01:safety_checks"]
    assert institutional_item["title"] == "Query Playbook - Safety Checks"
    assert "Section: Safety Checks" in institutional_item["body"]


def test_context_compiler_includes_promoted_knowledge_layers(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    db_dir = repo_root / "state"
    db_dir.mkdir(parents=True)
    db_path = db_dir / "events.db"
    knowledge_db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)
    run_migrations(db_path)

    (repo_root / "ops" / "cards").mkdir(parents=True)
    (repo_root / "ops" / "knowledge").mkdir(parents=True)
    decision_file = repo_root / "ops" / "knowledge" / "decisions.md"
    decision_file.write_text(
        "- **DECISION [2026-03-26]**: Use promoted knowledge before raw context.\n"
        "  rationale: Raw chunks are fallback evidence only.\n",
        encoding="utf-8",
    )

    FactRepository(db_path).upsert(
        FactRecord(
            fact_id="fact_repo_path",
            namespace="SecondBrain",
            subject="SecondBrain repo path",
            predicate="is",
            object_text="/path/to/repo",
            canonical_text="The SecondBrain repo path is /path/to/repo.",
            confidence=0.95,
            source_priority=0.9,
        )
    )
    WorkflowRepository(db_path).upsert(
        WorkflowAsset(
            workflow_id="wf_migrate",
            title="Migration workflow",
            workflow_type="runbook",
            trigger_patterns=["migration", "alembic"],
            steps_markdown="1. Run `uv run alembic upgrade head`\n2. Run `sb ingest-pipeline docs/`",  # noqa: E501
            confidence=0.92,
        )
    )
    ArtifactStore(db_path).add_open_loop(
        OpenLoopItem(
            open_loop_id="loop_runbook",
            title="Update operator runbook",
            body="Refresh the runbook after the migration workflow changes.",
            owner="ops",
            due_hint="2026-04-01",
            priority=0.91,
        )
    )
    DecisionCatalog(db_path).extract_from_markdown(decision_file)

    compiler = ContextCompiler(db_path=db_path, repo_root=repo_root, vector_store=None)
    payload = compiler.compile()

    assert payload["layers"].get("MEMORY", 0) >= 2
    assert payload["layers"].get("DECISION", 0) >= 1
    assert payload["layers"].get("RUNTIME", 0) >= 1

    with sqlite3.connect(str(knowledge_db_path)) as conn:
        rows = conn.execute(
            "SELECT id, title, body, layer FROM context_items ORDER BY id"
        ).fetchall()
    items = {row[0]: {"title": row[1], "body": row[2], "layer": row[3]} for row in rows}

    assert "promoted_fact:fact_repo_path" in items
    assert items["promoted_fact:fact_repo_path"]["layer"] == "MEMORY"
    assert "/path/to/repo" in items["promoted_fact:fact_repo_path"]["body"]

    assert "workflow:wf_migrate" in items
    assert items["workflow:wf_migrate"]["layer"] == "MEMORY"
    assert "alembic upgrade head" in items["workflow:wf_migrate"]["body"]

    assert "open_loop:loop_runbook" in items
    assert items["open_loop:loop_runbook"]["layer"] == "RUNTIME"
    assert "Update operator runbook" in items["open_loop:loop_runbook"]["body"]

    assert any(key.startswith("decision:dec_") for key in items)
