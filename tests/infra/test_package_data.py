"""Packaging guardrails for runtime SDK assets."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path

import pytest
from setuptools import find_namespace_packages

pytestmark = [pytest.mark.integration]


ROOT = Path(__file__).resolve().parents[2]
PYPROJECT_PATH = ROOT / "pyproject.toml"
MANIFEST_PATH = ROOT / "MANIFEST.in"
PACKAGE_ARTIFACTS_ENV = "SB_PACKAGE_ARTIFACTS"
PACKAGE_ARTIFACTS_DIR_ENV = "SB_PACKAGE_ARTIFACTS_DIR"

EXPECTED_AGENT_CATALOG_COUNT = 30
EXPECTED_BRAIN_RUNTIME_ASSETS = [
    "brain/autotune/specs/repl_prompt.yaml",
    "brain/autotune/specs/memory_retrieval.yaml",
    "brain/autotune/specs/vault_retrieval.yaml",
    "brain/patterns/py.typed",
    "brain/db/migrations/025_agent_registry.sql",
    "brain/db/migrations/runtime/001_baseline.sql",
    "brain/db/migrations/knowledge/001_baseline.sql",
    "brain/db/migrations/memory/001_baseline.sql",
    "brain/db/migrations/travel/001_baseline.sql",
    "brain/db/migrations/work/001_baseline.sql",
    "brain/ui_schema/cli_schema.json",
    "brain/serve/static/index.html",
    "brain/serve/static/favicon.png",
    "brain/serve/static/secondbrain-logo-256.png",
    "brain/prompts/specs/context/context.compaction.summarize.v1.yaml",
    "brain/prompts/specs/antahkarana/antahkarana.cognitive_loop.system.v1.yaml",
]
EXPECTED_RUNTIME_ASSETS = [
    *EXPECTED_BRAIN_RUNTIME_ASSETS,
    "contracts/registry/indriya_capabilities.yaml",
    "contracts/snapshot/v1/snapshot.schema.json",
    "contracts/snapshot/v2/snapshot.schema.json",
]
STATIC_REF_RE = re.compile(r"""(?:src|href)=["'](/[^"']+)["']""")
MARKDOWN_LINK_RE = re.compile(r"!?\[[^\]]+\]\(([^)]+)\)")


def _pyproject() -> dict:
    with PYPROJECT_PATH.open("rb") as handle:
        return tomllib.load(handle)


def _package_data_matches(package_root: Path, relative_path: str, patterns: list[str]) -> bool:
    target = package_root / relative_path
    return any(
        target in {candidate for candidate in package_root.glob(pattern) if candidate.is_file()}
        for pattern in patterns
    )


def _agent_catalog_prompt_paths() -> list[str]:
    return sorted(
        str(path.relative_to(ROOT))
        for path in (ROOT / "brain/prompts/specs/agents").glob("agents.catalog.*.yaml")
    )


def _brain_relative(path: str) -> str:
    return str(Path(path).relative_to("brain"))


def _static_reference_paths() -> list[str]:
    index = ROOT / "brain/serve/static/index.html"
    refs = []
    for match in STATIC_REF_RE.finditer(index.read_text(encoding="utf-8")):
        ref = match.group(1).lstrip("/")
        refs.append(str(Path("brain/serve/static") / ref))
    return sorted(set(refs))


def _minimal_v1_snapshot() -> dict:
    return {
        "meta": {
            "snapshot_id": "package-smoke",
            "schema_version": "v1",
            "created_at": "2026-05-04T00:00:00Z",
            "as_of": "2026-05-04T00:00:00Z",
            "sources_included": ["context"],
            "sdk_version": "0.0.0-test",
        },
        "payload": {
            "context": {
                "facts": {"purpose": "package smoke"},
                "preferences": [],
                "open_loops": [],
                "prior_decisions": [],
            }
        },
    }


def _artifact_paths_from_env() -> tuple[Path, ...]:
    explicit = os.environ.get(PACKAGE_ARTIFACTS_ENV)
    if explicit:
        return tuple(Path(item).expanduser() for item in explicit.split(os.pathsep) if item)

    artifact_dir = os.environ.get(PACKAGE_ARTIFACTS_DIR_ENV)
    if not artifact_dir:
        return ()

    root = Path(artifact_dir).expanduser()
    return tuple(sorted([*root.glob("*.whl"), *root.glob("*.tar.gz")]))


def _artifact_members(path: Path) -> set[str]:
    if path.suffix == ".whl":
        with zipfile.ZipFile(path) as wheel:
            return set(wheel.namelist())
    if path.name.endswith(".tar.gz"):
        with tarfile.open(path, "r:gz") as sdist:
            return {_strip_sdist_root(member.name) for member in sdist.getmembers()}
    raise AssertionError(f"Unsupported package artifact: {path}")


def _strip_sdist_root(member: str) -> str:
    parts = Path(member).parts
    if len(parts) <= 1:
        return member
    return str(Path(*parts[1:]))


def _has_member(members: set[str], expected: str) -> bool:
    return expected in members or any(member.endswith(f"/{expected}") for member in members)


def _package_artifacts_or_skip() -> tuple[Path, ...]:
    paths = _artifact_paths_from_env()
    if not paths:
        pytest.skip(
            f"set {PACKAGE_ARTIFACTS_ENV} or {PACKAGE_ARTIFACTS_DIR_ENV} to inspect built artifacts"
        )

    missing = [path for path in paths if not path.is_file()]
    assert not missing, f"Package artifacts not found: {missing}"
    return paths


def _wheel_or_skip(paths: tuple[Path, ...]) -> Path:
    wheels = [path for path in paths if path.suffix == ".whl"]
    if not wheels:
        pytest.skip(f"{PACKAGE_ARTIFACTS_ENV}/{PACKAGE_ARTIFACTS_DIR_ENV} did not include a wheel")
    assert len(wheels) == 1, f"Expected one wheel artifact, found {wheels}"
    return wheels[0]


def test_package_discovery_excludes_generated_output_and_includes_contracts() -> None:
    pyproject = _pyproject()
    setuptools_config = pyproject["tool"]["setuptools"]
    config = setuptools_config["packages"]["find"]

    assert pyproject["project"]["license"] == "MIT"
    assert pyproject["project"]["license-files"] == ["LICENSE"]
    assert setuptools_config["include-package-data"] is False
    packages = set(
        find_namespace_packages(
            where=str(ROOT),
            include=list(config["include"]),
            exclude=list(config["exclude"]),
        )
    )

    assert "brain.sdk" in packages
    assert "contracts" in packages
    assert "brain.out" not in packages
    assert not any(package.startswith("brain.out.") for package in packages)


def test_pypi_metadata_points_at_public_docs_and_dedicated_readme() -> None:
    project = _pyproject()["project"]

    assert project["readme"] == {
        "file": "README.pypi.md",
        "content-type": "text/markdown",
    }
    assert project["license"] == "MIT"
    assert project["license-files"] == ["LICENSE"]
    assert project["urls"] == {
        "Homepage": "https://sb.chat/",
        "Documentation": "https://sb.chat/",
        "Quickstart": "https://sb.chat/tutorials/quickstart/",
        "Memory API": "https://sb.chat/reference/memory-api/",
    }


def test_pypi_readme_uses_absolute_markdown_links() -> None:
    readme = _pyproject()["project"]["readme"]
    readme_path = ROOT / readme["file"]
    text = readme_path.read_text(encoding="utf-8")

    relative_targets = []
    for match in MARKDOWN_LINK_RE.finditer(text):
        target = match.group(1).strip().split(maxsplit=1)[0]
        if not target.startswith(("https://", "http://", "mailto:", "#")):
            relative_targets.append(target)

    assert relative_targets == []
    assert "media/" not in text
    assert "github.com/contextosai/SecondBrain" not in text


def test_package_data_includes_runtime_assets_needed_after_install() -> None:
    package_data = _pyproject()["tool"]["setuptools"]["package-data"]
    brain_patterns = list(package_data["brain"])
    contract_patterns = list(package_data["contracts"])

    agent_catalog_paths = _agent_catalog_prompt_paths()
    assert len(agent_catalog_paths) == EXPECTED_AGENT_CATALOG_COUNT

    for relative_path in [
        *[_brain_relative(path) for path in agent_catalog_paths],
        *[_brain_relative(path) for path in EXPECTED_BRAIN_RUNTIME_ASSETS],
        *[_brain_relative(path) for path in _static_reference_paths()],
    ]:
        assert _package_data_matches(ROOT / "brain", relative_path, brain_patterns), relative_path

    for relative_path in [
        "snapshot/v1/snapshot.schema.json",
        "snapshot/v2/snapshot.schema.json",
        "registry/indriya_capabilities.yaml",
        "README.md",
    ]:
        assert _package_data_matches(ROOT / "contracts", relative_path, contract_patterns), (
            relative_path
        )


def test_manifest_prunes_generated_output_and_grafts_runtime_assets() -> None:
    manifest = MANIFEST_PATH.read_text(encoding="utf-8")

    for line in [
        "graft contracts",
        "recursive-include brain/prompts/specs *.yaml",
        "recursive-include brain/db/migrations *.sql",
        "recursive-include brain/serve/static *",
        "recursive-include brain/ui_schema *.json",
        "prune brain/out",
    ]:
        assert line in manifest


def test_source_runtime_smoke_resolves_installed_package_resources() -> None:
    from brain.agent_builder.catalog import iter_builtin_agent_definitions
    from brain.contracts.paths import registry_contract_path, snapshot_schema_path
    from brain.prompts import PromptStore
    from brain.sdk.compat.registry import SchemaVersionRegistry

    catalog_definitions = iter_builtin_agent_definitions()
    assert len(catalog_definitions) == EXPECTED_AGENT_CATALOG_COUNT

    prompt = PromptStore(allow_overrides=False).resolve("context.compaction.summarize")
    assert prompt.prompt_id == "context.compaction.summarize"
    assert prompt.version == "1.0.0"

    snapshot_v1 = snapshot_schema_path("v1")
    snapshot_v2 = snapshot_schema_path("v2")
    registry_contract = registry_contract_path("indriya_capabilities.yaml")

    assert snapshot_v1.is_file()
    assert snapshot_v1.parts[-3:] == ("snapshot", "v1", "snapshot.schema.json")
    assert snapshot_v2.is_file()
    assert snapshot_v2.parts[-3:] == ("snapshot", "v2", "snapshot.schema.json")
    assert registry_contract.is_file()
    assert registry_contract.parts[-2:] == ("registry", "indriya_capabilities.yaml")

    assert SchemaVersionRegistry().validate(_minimal_v1_snapshot()) == []


def test_built_artifacts_include_runtime_assets_and_exclude_generated_output() -> None:
    artifacts = _package_artifacts_or_skip()
    expected_paths = [
        *_agent_catalog_prompt_paths(),
        *EXPECTED_RUNTIME_ASSETS,
        *_static_reference_paths(),
    ]
    assert len(_agent_catalog_prompt_paths()) == EXPECTED_AGENT_CATALOG_COUNT

    seen_suffixes = {".whl" if path.suffix == ".whl" else ".tar.gz" for path in artifacts}
    assert ".whl" in seen_suffixes
    assert ".tar.gz" in seen_suffixes

    for artifact in artifacts:
        members = _artifact_members(artifact)
        for expected in expected_paths:
            assert _has_member(members, expected), f"{artifact.name} missing {expected}"

        assert not any(
            member == "brain/out" or member.startswith("brain/out/") for member in members
        )


def test_zipped_wheel_import_smoke_for_runtime_package_resources(tmp_path: Path) -> None:
    wheel = _wheel_or_skip(_package_artifacts_or_skip()).resolve()
    smoke = f"""
import json
import sys

sys.path.insert(0, {str(wheel)!r})

import brain
import contracts
from brain.agent_builder.catalog import iter_builtin_agent_definitions
from brain.contracts.paths import registry_contract_path, snapshot_schema_path
from brain.prompts import PromptStore
from brain.sdk.compat.registry import SchemaVersionRegistry

wheel_prefix = {str(wheel)!r}
snapshot = {json.dumps(_minimal_v1_snapshot())}
catalog_definitions = iter_builtin_agent_definitions()
prompt = PromptStore(allow_overrides=False).resolve("context.compaction.summarize")
snapshot_v1 = snapshot_schema_path("v1")
snapshot_v2 = snapshot_schema_path("v2")
registry_contract = registry_contract_path("indriya_capabilities.yaml")
errors = SchemaVersionRegistry().validate(snapshot)

assert len(catalog_definitions) == {EXPECTED_AGENT_CATALOG_COUNT}
assert str(brain.__file__).startswith(wheel_prefix), brain.__file__
assert str(contracts.__file__).startswith(wheel_prefix), contracts.__file__
assert prompt.prompt_id == "context.compaction.summarize"
assert prompt.version == "1.0.0"
assert snapshot_v1.is_file(), snapshot_v1
assert snapshot_v1.parts[-3:] == ("snapshot", "v1", "snapshot.schema.json")
assert snapshot_v2.is_file(), snapshot_v2
assert snapshot_v2.parts[-3:] == ("snapshot", "v2", "snapshot.schema.json")
assert registry_contract.is_file(), registry_contract
assert registry_contract.parts[-2:] == ("registry", "indriya_capabilities.yaml")
assert errors == [], errors
print(json.dumps({{"catalog_count": len(catalog_definitions), "prompt_id": prompt.prompt_id}}))
"""
    result = subprocess.run(
        [sys.executable, "-I", "-c", smoke],
        cwd=tmp_path,
        env={"PATH": os.environ.get("PATH", "")},
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )
    assert json.loads(result.stdout) == {
        "catalog_count": EXPECTED_AGENT_CATALOG_COUNT,
        "prompt_id": "context.compaction.summarize",
    }
