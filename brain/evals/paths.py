"""Path helpers for committed eval fixture datasets."""

from __future__ import annotations

from pathlib import Path


EVAL_FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
REPO_RELATIVE_EVAL_FIXTURES_DIR = Path("brain/evals/fixtures")


def eval_fixture_path(*parts: str) -> Path:
    """Return an absolute path to a committed eval fixture."""

    return EVAL_FIXTURES_DIR.joinpath(*parts)


def repo_relative_eval_fixture_path(*parts: str) -> Path:
    """Return the repo-relative spelling used in help text and docs."""

    return REPO_RELATIVE_EVAL_FIXTURES_DIR.joinpath(*parts)


def resolve_eval_fixture_path(path: str | Path) -> Path:
    """Resolve current or legacy repo-relative fixture paths.

    Root-level ``evals/...`` was used before fixtures moved under
    ``brain/evals/fixtures``. Accept it as an alias when the old path is absent.
    """

    candidate = Path(path)
    if candidate.exists() or candidate.is_absolute():
        return candidate

    parts = candidate.parts
    if parts[:1] == ("evals",):
        fixture = eval_fixture_path(*parts[1:])
        if fixture.exists():
            return fixture

    fixture_prefix = REPO_RELATIVE_EVAL_FIXTURES_DIR.parts
    if parts[: len(fixture_prefix)] == fixture_prefix:
        fixture = eval_fixture_path(*parts[len(fixture_prefix) :])
        if fixture.exists():
            return fixture

    return candidate
