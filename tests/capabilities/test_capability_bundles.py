from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from brain.agent_builder.models import AgentManifest, CapabilitiesSpec
from brain.agent_builder.registry import AgentRegistry
from brain.capabilities import (
    CapabilityPathResolver,
    PathResolutionError,
    build_capability_inventory,
    load_capability_bundle_file,
    validate_capability_bundle_file,
)
from brain.cli import app
from brain.config import get_repo_root, get_settings

runner = CliRunner()


def _write_yaml(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(payload, sort_keys=True), encoding="utf-8")


def _bundle_payload() -> dict:
    return {
        "spec_version": "1.0",
        "id": "demo.bundle",
        "version": "0.1.0",
        "title": "Demo Bundle",
        "tags": ["demo", "demo"],
        "agents": [
            {
                "id": "planner",
                "agent_id": "agent-planner",
                "title": "Planner",
                "tags": ["planning"],
            }
        ],
        "workflows": [
            {
                "id": "briefing",
                "workflow_id": "daily.briefing",
                "version": "1.0.0",
                "path": "workflows/briefing.yaml",
            }
        ],
        "prompt_packs": [
            {
                "id": "planner-prompts",
                "pack_id": "prompts.planner",
                "files": {"system": "file://prompts/system.md"},
            }
        ],
        "middleware": [
            {
                "id": "observation-hooks",
                "hook_points": ["after_tool_call", "before_tool_call"],
            }
        ],
        "eval_suites": [
            {
                "id": "smoke",
                "suite_id": "demo.smoke",
                "cases": "evals/smoke.jsonl",
                "coverage_targets": ["agent:planner", "workflow:briefing"],
                "gate_required": True,
            }
        ],
        "quality": {"coverage_targets": ["agent:planner"], "release_gate": True},
    }


def test_capability_bundle_loads_and_summarizes(tmp_path: Path) -> None:
    bundle_path = tmp_path / "bundle.yaml"
    _write_yaml(bundle_path, _bundle_payload())

    bundle = load_capability_bundle_file(bundle_path)
    assert bundle.id == "demo.bundle"
    assert bundle.tags == ["demo"]
    assert bundle.counts_by_kind() == {
        "agent": 1,
        "workflow": 1,
        "prompt_pack": 1,
        "middleware": 1,
        "eval_suite": 1,
    }

    result = validate_capability_bundle_file(bundle_path)
    assert result.valid is True
    assert result.bundle is not None
    assert result.bundle.total_contributions == 5
    assert result.coverage is not None
    assert result.coverage.quality_targets == ["agent:planner"]
    assert result.coverage.eval_targets == ["agent:planner", "workflow:briefing"]
    assert result.coverage.gate_targets == ["agent:planner", "workflow:briefing"]


def test_capability_bundle_rejects_duplicate_contribution_ids(tmp_path: Path) -> None:
    payload = _bundle_payload()
    payload["agents"].append({"id": "planner", "title": "Duplicate Planner"})
    bundle_path = tmp_path / "bundle.yaml"
    _write_yaml(bundle_path, payload)

    result = validate_capability_bundle_file(bundle_path)
    assert result.valid is False
    assert "Duplicate contribution ids" in result.errors[0]


def test_capability_bundle_rejects_unknown_eval_coverage_targets(tmp_path: Path) -> None:
    payload = _bundle_payload()
    payload["eval_suites"][0]["coverage_targets"].append("agent:missing")
    bundle_path = tmp_path / "bundle.yaml"
    _write_yaml(bundle_path, payload)

    result = validate_capability_bundle_file(bundle_path)

    assert result.valid is False
    assert any("eval_suites.smoke.coverage_targets" in error for error in result.errors)


def test_capability_bundle_rejects_quality_targets_without_eval_coverage(
    tmp_path: Path,
) -> None:
    payload = _bundle_payload()
    payload["quality"]["coverage_targets"] = ["workflow:briefing"]
    payload["eval_suites"][0]["coverage_targets"] = ["agent:planner"]
    bundle_path = tmp_path / "bundle.yaml"
    _write_yaml(bundle_path, payload)

    result = validate_capability_bundle_file(bundle_path)

    assert result.valid is False
    assert any(
        "not covered by any eval suite: workflow:briefing" in error for error in result.errors
    )


def test_capability_bundle_release_gate_requires_gate_coverage(tmp_path: Path) -> None:
    payload = _bundle_payload()
    payload["eval_suites"][0]["gate_required"] = False
    bundle_path = tmp_path / "bundle.yaml"
    _write_yaml(bundle_path, payload)

    result = validate_capability_bundle_file(bundle_path)

    assert result.valid is False
    assert any("quality.release_gate requires" in error for error in result.errors)
    assert any("not covered by a gate_required eval suite" in error for error in result.errors)


def test_capability_bundle_smoke_required_needs_eval_suite(tmp_path: Path) -> None:
    payload = _bundle_payload()
    payload.pop("eval_suites")
    payload["quality"] = {"smoke_required": True, "coverage_targets": []}
    bundle_path = tmp_path / "bundle.yaml"
    _write_yaml(bundle_path, payload)

    result = validate_capability_bundle_file(bundle_path)

    assert result.valid is False
    assert any("quality.smoke_required requires" in error for error in result.errors)


def test_capability_path_resolver_supports_config_relative_file_refs(tmp_path: Path) -> None:
    base_dir = tmp_path / "bundle"
    prompt = base_dir / "prompts" / "system.md"
    prompt.parent.mkdir(parents=True)
    prompt.write_text("system prompt\n", encoding="utf-8")

    resolver = CapabilityPathResolver(base_dir=base_dir)
    resolved = resolver.resolve("file://prompts/system.md", must_exist=True)
    assert resolved.path == prompt.resolve()
    repo_resolved = resolver.resolve("repo://pyproject.toml", must_exist=True)
    assert repo_resolved.path == (get_repo_root() / "pyproject.toml").resolve()

    with pytest.raises(PathResolutionError):
        resolver.resolve("../outside.md")


def test_capabilities_cli_validate_outputs_json(tmp_path: Path) -> None:
    bundle_path = tmp_path / "bundle.yaml"
    _write_yaml(bundle_path, _bundle_payload())

    result = runner.invoke(app, ["capabilities", "validate", str(bundle_path), "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["valid"] is True
    assert payload["bundle"]["id"] == "demo.bundle"
    assert payload["bundle"]["counts"]["middleware"] == 1
    assert payload["coverage"]["quality_targets"] == ["agent:planner"]


def test_capabilities_inventory_cli_unifies_existing_registries(test_env, tmp_path: Path) -> None:
    settings = get_settings()
    workflow_dir = tmp_path / "workflows"
    settings.workflow_paths = [str(workflow_dir)]
    settings.workflow_overlay_paths = []
    _write_yaml(
        workflow_dir / "release.yaml",
        {
            "id": "release.brief",
            "version": "1.0.0",
            "title": "Release Brief",
            "tags": ["release"],
            "steps": [{"id": "synthesize", "type": "synthesize"}],
        },
    )
    AgentRegistry.from_settings(settings).register_agent(
        AgentManifest(
            name="Capability Demo Agent",
            description="Inventory test agent",
            capabilities=CapabilitiesSpec(intents=["plan"], tags=["demo"], domains=["ops"]),
        )
    )

    result = runner.invoke(app, ["capabilities", "list", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    rows = {(item["kind"], item["id"]): item for item in payload["items"]}
    assert ("workflow", "release.brief") in rows
    assert any(
        item["kind"] == "agent" and item["title"] == "Capability Demo Agent"
        for item in payload["items"]
    )
    assert ("plugin", "teams") in rows
    assert payload["counts_by_kind"]["workflow"] == 1


def test_kind_filtered_inventory_does_not_touch_unrequested_registries(monkeypatch) -> None:
    def _fail_if_called(**_kwargs):
        raise AssertionError("unrequested registry was loaded")

    monkeypatch.setattr("brain.capabilities.inventory._workflow_items", _fail_if_called)
    monkeypatch.setattr("brain.capabilities.inventory._agent_items", _fail_if_called)

    inventory = build_capability_inventory(settings=get_settings(), kinds=["plugin"])

    rows = {(item.kind, item.id) for item in inventory.items}
    assert ("plugin", "teams") in rows
