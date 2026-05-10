"""Guardrail that keeps requirements.txt synchronized with core package metadata."""

from __future__ import annotations

from pathlib import Path
import tomllib


REPO_ROOT = Path(__file__).resolve().parents[2]
PYPROJECT_PATH = REPO_ROOT / "pyproject.toml"
REQUIREMENTS_PATH = REPO_ROOT / "requirements.txt"


def _load_pyproject_dependencies() -> list[str]:
    with PYPROJECT_PATH.open("rb") as handle:
        payload = tomllib.load(handle)
    return list(payload["project"]["dependencies"])


def _load_requirements() -> list[str]:
    lines = REQUIREMENTS_PATH.read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]


def test_requirements_txt_matches_core_project_dependencies() -> None:
    pyproject_dependencies = _load_pyproject_dependencies()
    requirements = _load_requirements()

    missing = sorted(set(pyproject_dependencies) - set(requirements))
    unexpected = sorted(set(requirements) - set(pyproject_dependencies))

    assert not missing and not unexpected and len(requirements) == len(pyproject_dependencies), (
        "requirements.txt drift detected. "
        f"missing={missing} unexpected={unexpected} "
        f"pyproject_count={len(pyproject_dependencies)} requirements_count={len(requirements)}"
    )
