"""CLI tests for knowledge command routing."""

from __future__ import annotations
import pytest

import json

from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.knowledge import EvidenceLink, EvidenceRepository, FactRecord, FactRepository
from brain.state import run_migrations

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_knowledge_inspect_reads_split_knowledge_db(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)

    fact_repo = FactRepository(settings.paths.db_path)
    evidence_repo = EvidenceRepository(settings.paths.db_path)
    fact_repo.upsert(
        FactRecord(
            fact_id="fact_repo_path",
            namespace="tests",
            subject="SecondBrain",
            predicate="repo_path",
            object_text="/opt/SecondBrain",
            canonical_text="SecondBrain repo path is /opt/SecondBrain",
            confidence=0.9,
        )
    )
    evidence_repo.add(
        EvidenceLink(
            evidence_id="ev_fact_repo_path",
            target_type="fact",
            target_id="fact_repo_path",
            artifact_id="artifact_repo_path",
            segment_id="seg_repo_path",
            quote_text="SecondBrain repo path is /opt/SecondBrain",
        )
    )

    result = runner.invoke(app, ["knowledge", "inspect", "fact_repo_path", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["type"] == "fact"
    assert payload["record"]["fact_id"] == "fact_repo_path"
    assert len(payload["evidence"]) == 1


def test_knowledge_assimilation_cli_lifecycle(test_env) -> None:
    _ = test_env

    shravan = runner.invoke(
        app,
        [
            "knowledge",
            "shravan",
            "add",
            "Good AI agents should use eval harnesses before production.",
            "--source",
            "engineering_discussion",
            "--title",
            "Agent eval discussion",
            "--authority",
            "secondary",
            "--trust-score",
            "0.8",
            "--relevance-score",
            "0.9",
            "--json",
        ],
    )

    assert shravan.exit_code == 0, shravan.output
    shravan_payload = json.loads(shravan.stdout)
    shravan_id = shravan_payload["record"]["shravan_id"]
    assert shravan_payload["record"]["stage"] == "shravan"
    assert shravan_payload["knowledge_maturity"]["overall_state"] == "captured_not_yet_reflected"

    manan = runner.invoke(app, ["knowledge", "manan", "reflect", shravan_id, "--json"])

    assert manan.exit_code == 0, manan.output
    manan_payload = json.loads(manan.stdout)
    manan_id = manan_payload["record"]["manan_id"]
    assert manan_payload["record"]["stage"] == "manan"
    assert manan_payload["knowledge_maturity"]["overall_state"] == "reflected_not_yet_practiced"

    nididhyasan = runner.invoke(
        app,
        [
            "knowledge",
            "nididhyasan",
            "implement",
            manan_id,
            "--type",
            "checklist",
            "--title",
            "Add agent release eval checklist",
            "--json",
        ],
    )

    assert nididhyasan.exit_code == 0, nididhyasan.output
    nididhyasan_payload = json.loads(nididhyasan.stdout)
    assert nididhyasan_payload["record"]["stage"] == "nididhyasan"
    assert nididhyasan_payload["knowledge_maturity"]["overall_state"] in {
        "practice_started",
        "lived_memory",
    }

    status = runner.invoke(app, ["knowledge", "status", "--json"])
    assert status.exit_code == 0, status.output
    status_payload = json.loads(status.stdout)
    assert status_payload["counts"] == {"shravan": 1, "manan": 1, "nididhyasan": 1}
