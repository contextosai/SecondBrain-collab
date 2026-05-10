"""Builder-level refined context tests for legacy pack consumers."""

from __future__ import annotations
import pytest

import importlib
import json

from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.context_packs.builder import ContextPackBuilder
from brain.ingest.refinery import ContextRefineryService
from brain.db.migrator import run_migrations

pytestmark = [pytest.mark.integration]


runner = CliRunner()


class _NoopRetriever:
    def search(self, query: str, top_k: int = 5):
        _ = (query, top_k)
        return []


def _seed_refined_doc(tmp_path) -> None:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    doc_path = tmp_path / "builder-refined.md"
    doc_path.write_text(
        "# Runtime Notes\n\n"
        "We decided to keep PostgreSQL for event storage.\n\n"
        "The SecondBrain repo path is /opt/SecondBrain.\n\n"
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


def test_builder_prefers_refined_promoted_knowledge(test_env, tmp_path) -> None:
    _ = test_env
    _seed_refined_doc(tmp_path)
    settings = get_settings()

    builder = ContextPackBuilder(_NoopRetriever(), vault_path=settings.paths.vault)
    pack = builder.build("How do I run the migration workflow and what is the repo path?", top_k=5)

    anchors = [fact.source_anchor for fact in pack.relevant_facts]
    assert any(anchor.startswith("fact://") for anchor in anchors)
    assert any(anchor.startswith("workflow://") for anchor in anchors)
    assert any("Assign rollout owner" in loop for loop in pack.open_loops)
    assert any("PostgreSQL" in decision for decision in pack.prior_decisions)


def test_export_pack_uses_refined_builder_context(test_env, tmp_path) -> None:
    _ = test_env
    _seed_refined_doc(tmp_path)
    output_path = tmp_path / "export-pack.json"

    result = runner.invoke(
        app,
        [
            "export-pack",
            "What is the repo path and how do I run the migration?",
            "--format",
            "json",
            "--output",
            str(output_path),
        ],
    )
    assert result.exit_code == 0
    payload = json.loads(output_path.read_text(encoding="utf-8"))
    assert payload["schema_version"] == "context_pack.v1_compat"
    anchors = [fact["source_anchor"] for fact in payload["relevant_facts"]]
    assert any(anchor.startswith("fact://") for anchor in anchors)
    assert any(anchor.startswith("workflow://") for anchor in anchors)


def test_context_packs_package_exposes_service_not_builder() -> None:
    module = importlib.import_module("brain.context_packs")
    assert hasattr(module, "ContextPackService")
    assert hasattr(module, "legacy_context_pack_from_v2")
    assert not hasattr(module, "ContextPackBuilder")


def test_legacy_context_pack_round_trips_schema_version() -> None:
    from brain.context_packs.schema import ContextPack

    pack = ContextPack(intent="demo")
    payload = pack.to_dict()
    assert payload["schema_version"] == "context_pack.v1_compat"
    restored = ContextPack.from_dict(payload)
    assert restored.schema_version == "context_pack.v1_compat"
