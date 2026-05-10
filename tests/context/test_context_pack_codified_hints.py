"""Integration test for codified-context routing hints in ContextPackService."""

from __future__ import annotations

from pathlib import Path

from brain.config import get_settings
from brain.context import CodifiedContextService
from brain.context_packs import ContextPackService
from brain.ingest.refinery import ContextRefineryService
from brain.ingest import ArtifactStore, DistilledArtifact, DistilledArtifactType, OpenLoopItem
from brain.memory import LongTermMemory, MemoryStore, SourceEvidenceUnit, content_hash
from brain.state import EventLog
from brain.db.migrator import run_migrations


class _Result:
    def __init__(self, source_path: str) -> None:
        self.source_path = source_path
        self.anchor = source_path
        self.content = "runtime orchestration context"
        self.score = 0.9
        self.source_type = "keyword"


class _Retriever:
    def search(self, query: str, top_k: int = 5):
        _ = (query, top_k)
        return [_Result("brain/orchestrator/runtime.py")]


def test_context_pack_includes_routing_hints_and_logs_lookup(test_env) -> None:
    vault = test_env["vault"]
    state = test_env["state"]
    db_path = state / "events.db"
    event_log = EventLog(db_path)

    registry = state / "context_subsystems.yaml"
    registry.write_text(
        "version: '1.0'\n"
        "subsystems:\n"
        "  - id: orchestrator\n"
        "    description: orchestration\n"
        "    file_globs: ['brain/orchestrator/*.py']\n"
        "    spec_docs: ['docs/contextos_to_secondbrain_mapping.md']\n"
        "    keywords: ['orchestrator', 'runtime']\n"
        "    preferred_agent_profiles: ['planner']\n",
        encoding="utf-8",
    )
    codified = CodifiedContextService(
        registry_path=registry,
        retriever=_Retriever(),
        workspace_root=Path.cwd(),
    )

    service = ContextPackService(
        db_path=db_path,
        state_dir=state,
        vault_path=vault,
        retriever=_Retriever(),
        event_log=event_log,
        codified_context=codified,
    )

    pack = service.build("orchestrator runtime update", top_k=3, persist=False, include_plan=False)
    assert pack.routing_hints is not None
    assert "orchestrator" in pack.routing_hints.subsystems
    assert pack.routing_hints.suggested_agent == "planner"

    lookup_events = event_log.get_recent_events(limit=20, event_type="codified_context.lookup")
    suggest_events = event_log.get_recent_events(
        limit=20, event_type="codified_context.agent_suggested"
    )
    assert lookup_events
    assert suggest_events


def test_context_pack_prefers_durable_memory_and_structured_open_loops(test_env) -> None:
    vault = test_env["vault"]
    state = test_env["state"]
    db_path = state / "events.db"
    event_log = EventLog(db_path)

    memory_store = MemoryStore(db_path, event_log=event_log)
    durable = memory_store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="fact",
            content="SQLite was chosen because it is local-first and easy to ship.",
            content_hash=content_hash(
                "SQLite was chosen because it is local-first and easy to ship."
            ),
            importance=0.8,
            source_type="distilled_artifact",
            metadata={"evidence_refs": ["memory://sqlite-choice"]},
        )
    )
    memory_store.source_evidence_upsert(
        SourceEvidenceUnit(
            evidence_id="",
            source_type="capture",
            source_ref="capture:sqlite-meeting",
            anchor="vault/meeting.md#chunk-0",
            content="SQLite choice source note: local-first storage was the deciding factor.",
            content_hash="",
            chunk_index=0,
            chunk_count=1,
        )
    )

    artifact_store = ArtifactStore(db_path)
    artifact_store.add_artifact(
        DistilledArtifact(
            capture_id="cap_test",
            artifact_type=DistilledArtifactType.CONFLICT,
            title="Question: migration timing",
            body="Need to decide when the migration should run.",
            utility_score=0.7,
            trust_score=0.6,
            durability_score=0.5,
            novelty_score=0.5,
            evidence_refs=["vault://meeting"],
        )
    )
    artifact_store.add_open_loop(
        OpenLoopItem(
            capture_id="cap_test",
            title="Migration owner",
            body="Assign an owner for the migration rollout.",
            priority=0.9,
            evidence_refs=["vault://meeting"],
        )
    )

    service = ContextPackService(
        db_path=db_path,
        state_dir=state,
        vault_path=vault,
        retriever=_Retriever(),
        event_log=event_log,
    )

    pack = service.build("Why was SQLite chosen and what is still open?", top_k=3, persist=False)
    assert pack.pack_strategy == "memory_first"
    assert pack.durable_facts
    assert pack.durable_facts[0].memory_id == durable.memory_id
    assert pack.durable_facts[0].provenance == "memory_record"
    assert any(item.provenance == "source_evidence" for item in pack.evidence)
    assert any("Migration owner" in item for item in pack.open_loops)
    assert pack.conflicts
    assert pack.evidence


def test_context_pack_uses_refined_compiler_outputs_when_available(test_env, tmp_path) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    doc_path = tmp_path / "runtime-refinery.md"
    doc_path.write_text(
        "# Runtime Notes\n\n"
        "We decided to keep PostgreSQL for event storage.\n\n"
        "The repo path is /opt/SecondBrain.\n\n"
        "```bash\n"
        "uv run alembic upgrade head\n"
        "```\n\n"
        "- [ ] Assign rollout owner.\n",
        encoding="utf-8",
    )

    refinery = ContextRefineryService(
        settings.paths.db_path,
        ingest_settings=settings.ingest,
        scoring_settings=settings.scoring,
        promotion_settings=settings.promotion,
    )
    refinery.pipeline(str(doc_path))

    event_log = EventLog(settings.paths.db_path)
    service = ContextPackService(
        db_path=settings.paths.db_path,
        state_dir=settings.paths.state_dir,
        vault_path=settings.paths.vault,
        retriever=_Retriever(),
        event_log=event_log,
    )

    pack = service.build(
        "How do I run the migration and what is the repo path?",
        top_k=3,
        persist=False,
        include_plan=False,
    )
    assert pack.pack_strategy.startswith("refined_context_compiler:")
    assert any(fact.anchor in {"fact", "workflow_asset"} for fact in pack.relevant_facts)
    assert any("Assign rollout owner" in item for item in pack.open_loops)
