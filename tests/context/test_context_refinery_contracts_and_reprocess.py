"""Contracts and reprocess coverage for the context refinery."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.ingest.contract_validator import ContractValidationError, RefineryContractValidator

pytestmark = [pytest.mark.integration]


runner = CliRunner()


_SCHEMAS = [
    "contracts/runtime/raw_artifact.schema.json",
    "contracts/runtime/normalized_segment.schema.json",
    "contracts/runtime/segment_score.schema.json",
    "contracts/runtime/promotion_record.schema.json",
    "contracts/runtime/fact_record.schema.json",
    "contracts/runtime/decision_record.schema.json",
    "contracts/runtime/workflow_asset.schema.json",
    "contracts/runtime/open_loop_record.schema.json",
    "contracts/runtime/evidence_bundle.schema.json",
]

_REPO_ROOT = Path(__file__).resolve().parents[2]


def test_context_refinery_contract_files_exist_and_parse() -> None:
    for rel_path in _SCHEMAS:
        path = _REPO_ROOT / rel_path
        assert path.exists(), rel_path
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert payload["type"] == "object"
        assert payload["$id"].startswith("https://secondbrain.local/contracts/runtime/")


def test_context_refinery_validator_rejects_invalid_payload() -> None:
    validator = RefineryContractValidator()
    with pytest.raises(ContractValidationError):
        validator.validate_fact(
            {
                "fact_id": "fact_bad",
                "subject": "repo",
                "predicate": "path",
                "canonical_text": "/path/to/repo",
                "confidence": 0.9,
                "source_priority": 0.8,
                "metadata_json": {},
            }
        )


def test_ingest_reprocess_reuses_existing_artifacts_and_repromotes(test_env, tmp_path) -> None:
    _ = test_env
    doc_path = tmp_path / "reprocess-notes.md"
    doc_path.write_text(
        "# Reprocess Notes\n\n"
        "The repo path is /path/to/repo.\n\n"
        "```bash\n"
        "uv run alembic upgrade head\n"
        "```\n",
        encoding="utf-8",
    )

    first = runner.invoke(app, ["ingest-pipeline", str(doc_path), "--json"])
    assert first.exit_code == 0
    first_payload = json.loads(first.stdout)
    assert first_payload["added_count"] == 1

    second = runner.invoke(app, ["ingest-reprocess", str(doc_path), "--json"])
    assert second.exit_code == 0
    second_payload = json.loads(second.stdout)
    assert second_payload["selected_count"] == 1
    assert second_payload["reused_count"] == 1
    assert second_payload["added_count"] == 0
    assert any(count >= 1 for count in second_payload["promotions"].values())
