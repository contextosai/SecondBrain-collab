"""Canonical filesystem paths for committed SecondBrain contracts."""

from __future__ import annotations

import os
import tempfile
from contextlib import ExitStack
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path

_RESOURCE_STACK = ExitStack()


def repo_root() -> Path:
    """Return the repository root containing ``brain/`` and ``contracts/``."""
    return Path(__file__).resolve().parents[2]


def contracts_root() -> Path:
    """Return the root directory for committed contract assets."""
    if env_path := os.environ.get("SB_CONTRACTS_ROOT"):
        return Path(env_path)
    return _resource_path("contracts")


def runtime_contracts_dir() -> Path:
    """Return the directory for runtime JSON contracts.

    ``SB_CONTRACTS_DIR`` is preserved for backwards compatibility and points at
    this subdirectory rather than the full contract root.
    """
    if env_path := os.environ.get("SB_CONTRACTS_DIR"):
        return Path(env_path)
    return contracts_root() / "runtime"


def registry_contracts_dir() -> Path:
    """Return the committed registry defaults directory."""
    if env_path := os.environ.get("SB_REGISTRY_DIR"):
        return Path(env_path)
    return contracts_root() / "registry"


def snapshot_contracts_dir() -> Path:
    """Return the SDK snapshot contract versions directory."""
    return contracts_root() / "snapshot"


def marketing_contracts_dir() -> Path:
    """Return the marketing contract directory."""
    return contracts_root() / "marketing"


def workflows_contracts_dir() -> Path:
    """Return the workflow contract directory."""
    return contracts_root() / "workflows"


def runtime_contract_path(name: str) -> Path:
    """Return a runtime contract file path by filename."""
    return runtime_contracts_dir() / name


def registry_contract_path(name: str) -> Path:
    """Return a committed registry file path by filename."""
    return registry_contracts_dir() / name


def snapshot_schema_path(version: str = "v1") -> Path:
    """Return the snapshot schema path for a schema version directory."""
    return snapshot_contracts_dir() / version / "snapshot.schema.json"


def marketing_campaign_schema_path() -> Path:
    """Return the canonical CampaignSpec schema path."""
    return marketing_contracts_dir() / "campaign_spec.schema.json"


def workflow_schema_path() -> Path:
    """Return the canonical WorkflowSpec schema path."""
    return workflows_contracts_dir() / "workflow_spec.schema.json"


def parity_catalog_path() -> Path:
    """Return the committed parity catalog seed path."""
    return contracts_root() / "parity_catalog.yaml"


def semantic_id_spec_path() -> Path:
    """Return the semantic ID specification path."""
    return contracts_root() / "semantic_id_spec.md"


def _resource_path(package: str, relative_path: str = "") -> Path:
    """Return a filesystem path for a packaged resource tree.

    Editable installs already expose package data as normal files. Zipped wheel
    imports expose resources as Traversables, so keep an extraction context open
    for the process lifetime and hand callers a stable Path.
    """
    resource = resources.files(package)
    if relative_path:
        resource = resource.joinpath(*relative_path.split("/"))
    if isinstance(resource, Path):
        return resource
    if resource.is_file():
        return _RESOURCE_STACK.enter_context(resources.as_file(resource))

    tmp_dir = tempfile.TemporaryDirectory(prefix=f"{package.replace('.', '-')}-")
    root = Path(_RESOURCE_STACK.enter_context(tmp_dir))
    _copy_traversable_tree(resource, root)
    return root


def _copy_traversable_tree(source: Traversable, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    for child in source.iterdir():
        target = destination / child.name
        if child.is_dir():
            _copy_traversable_tree(child, target)
        else:
            target.write_bytes(child.read_bytes())
