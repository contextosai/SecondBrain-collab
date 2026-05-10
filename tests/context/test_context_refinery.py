"""Integration tests for the segment-level context refinery."""

from __future__ import annotations
import pytest

import json

from typer.testing import CliRunner

from brain.cli import app
from brain.config import ScoringSettings, get_settings
from brain.ingest.refinery import ContextRefineryService
from brain.ingest.scorer import SegmentScorer
from brain.ingest.types import NormalizedSegment, RawArtifact, SegmentType
from brain.knowledge import FactRepository, WorkflowRepository
from brain.providers.base import ProviderResult
from brain.db.migrator import run_migrations

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _sample_doc() -> str:
    return """# Runtime Context Notes

We decided to use PostgreSQL for runtime event storage because it is durable.

The SecondBrain repo path is /opt/SecondBrain and the runtime uses SQLite for the event log.

## Migration Workflow

```bash
uv run alembic upgrade head
sb ingest-pipeline docs/
```

- [ ] Update the operator runbook before release.

Thanks
Thanks
"""


class _RerankProvider:
    name = "test-rerank"

    def __init__(self, payload: dict[str, object] | str) -> None:
        self.payload = payload

    def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
        _ = (messages, tools, tool_choice, stream, timeout_s)
        text = self.payload if isinstance(self.payload, str) else json.dumps(self.payload)
        return ProviderResult(text=text)


def test_refinery_pipeline_promotes_high_signal_segments(test_env, tmp_path) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    doc_path = tmp_path / "runtime-notes.md"
    doc_path.write_text(_sample_doc(), encoding="utf-8")

    service = ContextRefineryService(
        settings.paths.db_path,
        ingest_settings=settings.ingest,
        scoring_settings=settings.scoring,
        promotion_settings=settings.promotion,
    )
    add_summary, normalized, scored, promoted = service.pipeline(str(doc_path))

    assert len(add_summary.added) == 1
    artifact_id = add_summary.added[0].artifact_id
    assert artifact_id in normalized
    assert artifact_id in scored
    assert artifact_id in promoted
    assert any(
        score.classification_label.value == "promote_to_decision" for score in scored[artifact_id]
    )
    assert any(
        score.classification_label.value == "promote_to_workflow_asset"
        for score in scored[artifact_id]
    )
    assert any(
        score.classification_label.value == "promote_to_open_loop" for score in scored[artifact_id]
    )

    fact_repo = FactRepository(settings.paths.db_path)
    workflow_repo = WorkflowRepository(settings.paths.db_path)
    facts = fact_repo.search("PostgreSQL runtime event storage", limit=5)
    workflows = workflow_repo.search("alembic upgrade", limit=5)

    assert facts
    assert workflows
    assert promoted[artifact_id].decisions
    assert promoted[artifact_id].open_loops


def test_refinery_cli_pipeline_and_context_compile(test_env, tmp_path) -> None:
    _ = test_env
    doc_path = tmp_path / "runtime-notes.md"
    doc_path.write_text(_sample_doc(), encoding="utf-8")

    pipeline = runner.invoke(app, ["ingest-pipeline", str(doc_path), "--json"])
    assert pipeline.exit_code == 0
    pipeline_payload = json.loads(pipeline.stdout)
    assert pipeline_payload["added_count"] == 1

    stats = runner.invoke(app, ["ingest-stats", "--json"])
    assert stats.exit_code == 0
    stats_payload = json.loads(stats.stdout)
    assert stats_payload["counts"]["raw_artifacts"] >= 1
    assert stats_payload["counts"]["promotion_records"] >= 1
    assert "quarantine_candidates" in stats_payload["counts"]
    assert "high_signal_segments" in stats_payload["counts"]
    assert "by_promotion_status" in stats_payload
    assert "by_utility_band" in stats_payload
    assert "top_artifacts" in stats_payload

    artifact_id = stats_payload["top_artifacts"][0]["artifact_id"]
    artifact_inspect = runner.invoke(app, ["ingest-inspect", artifact_id, "--json"])
    assert artifact_inspect.exit_code == 0
    artifact_payload = json.loads(artifact_inspect.stdout)
    assert artifact_payload["artifact"]["artifact_id"] == artifact_id
    assert artifact_payload["summary"]["segment_count"] >= 1
    assert artifact_payload["joined_segments"]
    assert artifact_payload["scores"]
    assert artifact_payload["promotion_records"]
    assert artifact_payload["joined_segments"][0]["explanation"]["summary"]
    assert "signals" in artifact_payload["joined_segments"][0]["explanation"]
    assert "thresholds" in artifact_payload["joined_segments"][0]["explanation"]

    inspect_result = runner.invoke(app, ["knowledge", "inspect", "SecondBrain repo path", "--json"])
    assert inspect_result.exit_code == 0
    inspect_payload = json.loads(inspect_result.stdout)
    assert inspect_payload["type"] == "search"
    assert inspect_payload["facts"]
    assert inspect_payload["summary"]["fact_count"] >= 1
    assert "evidence_count" in inspect_payload["facts"][0]

    compile_result = runner.invoke(
        app,
        ["context", "compile", "How do I run the migration workflow?", "--json"],
    )
    assert compile_result.exit_code == 0
    compile_payload = json.loads(compile_result.stdout)
    assert compile_payload["plan"]["intent"] in {"workflow_help", "troubleshooting"}
    assert compile_payload["selected_workflows"] or compile_payload["selected_facts"]
    assert compile_payload["provenance_records"]
    assert {"source_uri", "source_type", "retrieval_mode", "freshness_status"}.issubset(
        compile_payload["provenance_records"][0]
    )


def test_segment_scorer_llm_rerank_upgrades_borderline_segment() -> None:
    artifact = RawArtifact(
        artifact_id="artifact_llm",
        source_type="file",
        source_uri="/opt/SecondBrain/docs/release.md",
        title="Release Notes",
        body_text="Canonical release workflow.",
    )
    segment = NormalizedSegment.create(
        artifact_id=artifact.artifact_id,
        segment_index=0,
        segment_type=SegmentType.PARAGRAPH,
        normalized_text="Canonical release workflow for deploy readiness.",
        heading_path="Release",
    )
    base_settings = ScoringSettings()
    baseline = SegmentScorer(base_settings).score(artifact, [segment])[0]
    assert baseline.classification_label.value == "index_for_search"

    rerank_settings = base_settings.model_copy(
        update={
            "llm_rerank_enabled": True,
            "llm_rerank_provider": "openai",
        }
    )
    scorer = SegmentScorer(
        rerank_settings,
        llm_provider=_RerankProvider(
            {
                "confidence": 0.88,
                "utility_delta": 0.16,
                "suggested_label": "promote_to_workflow_asset",
                "signals": ["reusable operational workflow"],
                "blockers": [],
                "rationale": ["promote stable workflow guidance"],
            }
        ),
    )
    reranked = scorer.score(artifact, [segment])[0]

    assert reranked.utility_score > baseline.utility_score
    assert reranked.classification_label.value == "promote_to_workflow_asset"
    assert reranked.reasoning_json["llm_rerank"]["applied"] is True
    assert reranked.reasoning_json["llm_rerank"]["provider"] == "test-rerank"
    assert "+llm" in reranked.scoring_version


def test_segment_scorer_llm_rerank_ignores_low_confidence_or_invalid_payload() -> None:
    artifact = RawArtifact(
        artifact_id="artifact_llm_noop",
        source_type="file",
        source_uri="/opt/SecondBrain/docs/ops.md",
        title="Ops",
        body_text="Operator guidance.",
    )
    segment = NormalizedSegment.create(
        artifact_id=artifact.artifact_id,
        segment_index=0,
        segment_type=SegmentType.PARAGRAPH,
        normalized_text="Canonical operator workflow for release readiness.",
        heading_path="Ops",
    )
    rerank_settings = ScoringSettings(
        llm_rerank_enabled=True,
        llm_rerank_provider="openai",
    )

    low_confidence = SegmentScorer(
        rerank_settings,
        llm_provider=_RerankProvider(
            {
                "confidence": 0.31,
                "utility_delta": 0.18,
                "suggested_label": "promote_to_workflow_asset",
                "signals": ["reusable workflow"],
                "blockers": [],
                "rationale": ["weak confidence"],
            }
        ),
    ).score(artifact, [segment])[0]
    assert low_confidence.reasoning_json["llm_rerank"]["applied"] is False
    assert low_confidence.reasoning_json["llm_rerank"]["reason"] == "low_confidence"

    invalid = SegmentScorer(
        rerank_settings,
        llm_provider=_RerankProvider("not json"),
    ).score(artifact, [segment])[0]
    assert invalid.reasoning_json["llm_rerank"]["applied"] is False
    assert invalid.reasoning_json["llm_rerank"]["reason"] == "invalid_response"
