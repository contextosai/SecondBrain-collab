"""Workflow spec parsing and schema export tests."""

from __future__ import annotations

import json
from pathlib import Path

from brain.workflows.spec import export_workflow_schema, parse_workflow_payload


def test_parse_workflow_payload_with_legacy_aliases() -> None:
    payload = {
        "id": "legacy_workflow",
        "version": "1.0.0",
        "title": "Legacy",
        "policy": {"allowlist_tools": ["inspect_data"]},
        "steps": [{"id": "s1", "type": "synthesize", "template": "ok"}],
        "output": {"name": "report", "type": "markdown"},
    }

    spec = parse_workflow_payload(payload)

    assert spec.id == "legacy_workflow"
    assert spec.tool_policy.allowlist_tools == ["inspect_data"]
    assert len(spec.outputs) == 1
    assert spec.outputs[0].name == "report"


def test_export_workflow_schema(tmp_path: Path) -> None:
    out = tmp_path / "workflow_spec.schema.json"
    export_workflow_schema(out)

    assert out.exists()
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["title"] == "WorkflowSpec"
    assert "properties" in payload
    assert "steps" in payload["properties"]
