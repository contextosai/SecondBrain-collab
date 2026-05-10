"""Contract checks for rarely touched committed assets."""

from __future__ import annotations

import importlib.util
import json
import py_compile
import re
import struct
from pathlib import Path
from types import ModuleType

import yaml

from brain.agent_builder.models import (
    AgentManifest,
    CapabilitiesSpec,
    EvalSpec,
    MemorySpec,
    PromptsSpec,
    RuntimeSpec,
    SubagentsSpec,
    ToolsSpec,
)
from brain.cli.agents import _load_agent_manifest_payload
from brain.config_types_runtime import AgentProfileSettings
from brain.data_agent.catalog import build_semantic_catalog
from brain.grounded.evals.suite import load_eval_tasks
from brain.ontology import ENTITY_SEEDS, RELATION_SEEDS
from brain.skills.validator import validate_skill_folder
from brain.wiki import WikiIndex, WikiService
from brain.workflows.spec import coerce_input_value, load_workflow_file


REPO_ROOT = Path(__file__).resolve().parents[2]


def _healthcheck_text(service: dict) -> str:
    healthcheck = service.get("healthcheck") or {}
    test = healthcheck.get("test") or []
    if isinstance(test, list):
        return " ".join(str(item) for item in test)
    return str(test)


def test_committed_workflows_and_templates_parse() -> None:
    paths = [
        *sorted((REPO_ROOT / "ops" / "workflows").glob("*.yaml")),
        *sorted((REPO_ROOT / "ops" / "workflow_templates").glob("*.yaml")),
    ]
    assert paths

    parsed = [load_workflow_file(path) for path in paths]

    assert {item.spec.id for item in parsed} >= {
        "weekly_report",
        "data_debug",
        "context_qa_template",
        "data_summary_template",
        "eval_scorecard_template",
    }


def test_weekly_report_fixture_matches_workflow_inputs() -> None:
    spec = load_workflow_file(REPO_ROOT / "ops" / "workflows" / "weekly_report.yaml").spec
    fixture = json.loads(
        (REPO_ROOT / "ops" / "fixtures" / "workflow_input_weekly_report.json").read_text()
    )
    inputs = {item.name: item for item in spec.inputs}

    assert fixture
    assert set(fixture) <= set(inputs)
    for name, value in fixture.items():
        assert coerce_input_value(inputs[name], value) == value

    missing_required = {
        item.name for item in spec.inputs if item.required and item.default is None
    } - set(fixture)
    assert not missing_required


def test_ops_annotation_cards_feed_data_agent_catalog() -> None:
    cards_dir = REPO_ROOT / "ops" / "cards"
    card_paths = sorted(cards_dir.glob("*.yaml"))
    required_keys = {
        "id",
        "title",
        "layer",
        "description",
        "grain",
        "source",
        "caveats",
        "keywords",
        "updated_at",
    }

    assert card_paths
    for path in card_paths:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert isinstance(raw, dict)
        assert required_keys <= set(raw)
        assert raw["id"] == path.stem
        assert raw["layer"] == "ANNOTATION"
        assert str(raw["source"]).startswith("sqlite://")
        assert isinstance(raw["keywords"], list)
        assert re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", str(raw["updated_at"]))

    catalog = build_semantic_catalog(cards_dir=cards_dir, available_sources=[])
    assert {"context_items", "events", "long_term_memories", "workflow_runs"} <= set(
        catalog.datasets
    )
    assert "status = 'completed'" in catalog.default_filters("events")

    dataset_cards = (cards_dir / "dataset_cards.md").read_text(encoding="utf-8")
    assert dataset_cards.startswith("# Dataset Cards")
    assert "## events" in dataset_cards


def test_deploy_compose_healthchecks_avoid_missing_cli_tools() -> None:
    compose = yaml.safe_load((REPO_ROOT / "deploy" / "docker-compose.yml").read_text())
    services = compose["services"]

    healthchecks = {
        name: _healthcheck_text(service)
        for name, service in services.items()
        if service.get("healthcheck")
    }
    assert "curl" not in " ".join(healthchecks.values())
    assert "ollama list" in healthchecks["ollama"]
    assert "node -e" in healthchecks["n8n"]
    assert "redis-cli ping" in healthchecks["dify_redis"]
    assert "wget -q -O-" in healthchecks["dify_nginx"]

    redis_env = services["dify_redis"].get("environment") or []
    assert "REDISCLI_AUTH=${DIFY_REDIS_PASSWORD:-difyredis}" in redis_env


def test_grounded_reasoning_sample_tasks_parse() -> None:
    from brain.evals.paths import eval_fixture_path

    tasks = load_eval_tasks(eval_fixture_path("grounded_reasoning"))

    assert len(tasks) >= 5
    assert {task.id for task in tasks} >= {
        "gr_entity_01",
        "gr_synthesis_01",
        "gr_extraction_01",
        "gr_exhaustive_01",
        "gr_procedural_01",
    }


def test_agent_templates_match_current_manifest_contract() -> None:
    raw = _load_agent_manifest_payload(REPO_ROOT / "templates" / "agent" / "agent_spec.yaml")
    nested_contracts = {
        "runtime": RuntimeSpec,
        "capabilities": CapabilitiesSpec,
        "tools": ToolsSpec,
        "subagents": SubagentsSpec,
        "memory": MemorySpec,
        "prompts": PromptsSpec,
        "eval": EvalSpec,
    }

    assert not (set(raw) - set(AgentManifest.model_fields))
    for key, model in nested_contracts.items():
        assert key in raw
        assert not (set(raw[key]) - set(model.model_fields))

    manifest = AgentManifest.model_validate(raw)
    assert manifest.id == "agent-my-agent"
    assert manifest.entrypoint == "template_runtime"
    assert manifest.runtime.model_policy == []
    assert manifest.tools.tool_allowlist == ["vault.read"]

    profile = yaml.safe_load(
        (REPO_ROOT / "templates" / "agent" / "agent_profile.yaml").read_text(encoding="utf-8")
    )
    assert isinstance(profile, dict)
    assert profile.pop("name") == "custom"
    AgentProfileSettings.model_validate(profile)


def test_ontology_readme_documents_seeded_types() -> None:
    readme = (REPO_ROOT / "ontology" / "README.md").read_text(encoding="utf-8")

    documented_entities = set(
        re.findall(
            r"^\| `([^`]+)` \| [^|]+ \|$",
            readme.split("## Entity Types (seeded)", 1)[1].split("## Relation Types (seeded)", 1)[
                0
            ],
            flags=re.MULTILINE,
        )
    )
    assert {item["entity_type"] for item in ENTITY_SEEDS} <= documented_entities

    relation_section = readme.split("## Relation Types (seeded)", 1)[1].split("## CLI Commands", 1)[
        0
    ]
    for relation in RELATION_SEEDS:
        expected = (
            f"| `{relation['relation_type']}` | "
            f"{relation['from_entity_type']} → {relation['to_entity_type']} |"
        )
        assert expected in relation_section


def test_committed_skills_pass_strict_validation_without_warnings() -> None:
    skill_dirs = sorted(path for path in (REPO_ROOT / "skills").iterdir() if path.is_dir())

    assert skill_dirs
    for skill_dir in skill_dirs:
        results = validate_skill_folder(skill_dir, strict=True)
        assert not results, f"{skill_dir}: {[str(item) for item in results]}"


def test_mcp_builder_eval_script_uses_configured_model() -> None:
    script_path = REPO_ROOT / "skills" / "mcp-builder" / "scripts" / "evaluation.py"
    docs_path = REPO_ROOT / "skills" / "mcp-builder" / "reference" / "evaluation.md"

    py_compile.compile(str(script_path), doraise=True)
    combined = script_path.read_text(encoding="utf-8") + docs_path.read_text(encoding="utf-8")
    assert "claude-3-7-sonnet-20250219" not in combined
    assert "ANTHROPIC_MODEL" in combined


def test_committed_wiki_pages_are_markdown_not_json_wrappers() -> None:
    wiki_dir = REPO_ROOT / "wiki"
    pages = list(WikiService(wiki_dir).all_pages())
    index_text = WikiIndex(wiki_dir).read_index()

    assert len(pages) >= 20
    assert "```json" not in index_text
    for page in pages:
        assert "```json" not in page.body
        assert "page_content" not in page.body
        assert page.body.lstrip().startswith("#")


def test_devcontainer_json_parses() -> None:
    payload = json.loads((REPO_ROOT / ".devcontainer" / "devcontainer.json").read_text())

    assert payload["name"] == "SecondBrain"
    assert payload["image"].endswith("python:3.11")
    assert "pip install -e '.[dev]'" in payload["postCreateCommand"]
    assert 8000 in payload["forwardPorts"]
    assert payload["customizations"]["vscode"]["settings"]["python.testing.pytestArgs"] == [
        "-q",
        "--tb=short",
    ]


def test_e2e_markdown_fixtures_are_non_empty() -> None:
    fixture_paths = sorted((REPO_ROOT / ".e2e" / "fixtures").glob("*.md"))

    assert fixture_paths
    assert all(path.read_text(encoding="utf-8").strip() for path in fixture_paths)


def test_adapter_template_imports_and_handles_query() -> None:
    path = REPO_ROOT / "templates" / "adapter" / "adapter_template.py"
    spec = importlib.util.spec_from_file_location("_sb_adapter_template_contract", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    typed_module = module if isinstance(module, ModuleType) else None
    assert typed_module is not None
    assert typed_module.run_capability({"query": "status"}) == {"ok": True, "query": "status"}
    assert typed_module.run_capability({}) == {"error": "query required"}


def test_media_pngs_have_valid_headers() -> None:
    png_paths = sorted((REPO_ROOT / "media").glob("*.png"))

    assert png_paths
    for path in png_paths:
        data = path.read_bytes()
        assert data.startswith(b"\x89PNG\r\n\x1a\n")
        width, height = struct.unpack(">II", data[16:24])
        assert width > 0
        assert height > 0
