"""CLI tests for task template catalog listing."""

from __future__ import annotations
import pytest

import json
from typing import Any

from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _parse_payload(stdout: str) -> dict[str, Any]:
    payload = json.loads(stdout.strip())
    assert isinstance(payload, dict)
    return payload


def test_tasks_templates_lists_catalog_entries(test_env) -> None:
    _ = test_env
    result = runner.invoke(app, ["tasks", "templates", "--json"])
    assert result.exit_code == 0
    payload = _parse_payload(result.stdout)
    assert int(payload.get("count", 0)) >= 1

    templates = payload.get("templates")
    assert isinstance(templates, list)
    by_id = {str(item.get("template_id", "")): item for item in templates if isinstance(item, dict)}
    assert "tpl_decision_review" in by_id
    assert "tpl_code_feature" in by_id
    assert "tpl_code_bugfix" in by_id
    assert "tpl_eval_replay" in by_id
    decision = by_id["tpl_decision_review"]
    gates = (decision or {}).get("required_approval_by_risk", {})
    assert isinstance(gates, dict)
    assert "high" in gates
    assert "GATE_HIGH_RISK_REVIEW" in [str(item) for item in gates.get("high", [])]
    feature = by_id["tpl_code_feature"]
    assert "PO_ACCEPTANCE_CRITERIA" in [str(item) for item in feature.get("proof_obligations", [])]


def test_templates_alias_returns_catalog(test_env) -> None:
    _ = test_env
    result = runner.invoke(app, ["templates", "--json"])
    assert result.exit_code == 0
    payload = _parse_payload(result.stdout)
    templates = payload.get("templates")
    assert isinstance(templates, list)
    template_ids = [
        str(item.get("template_id", "")) for item in templates if isinstance(item, dict)
    ]
    assert "tpl_summary_local" in template_ids
