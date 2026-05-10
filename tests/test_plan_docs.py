"""Checks for active improvement plans under docs/plan."""

from __future__ import annotations

import re
import shlex
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DOCS_DIR = ROOT / "docs"
PLAN_DIR = ROOT / "docs" / "plan"
DOCS_INDEX = ROOT / "docs" / "INDEX.md"
MKDOCS_CONFIG = ROOT / "mkdocs.yml"
TEST_ENTRYPOINTS_DOC = ROOT / "docs" / "contributor" / "component-test-entrypoints.md"
ACTIVE_PLAN_STATUSES = {"proposed", "active"}
TEST_COMMAND_RE = re.compile(
    r"\b(pytest|npm run test|xcodebuild\b.*\btest|go test|make test[-\w]*)\b"
)
BACKTICK_COMMAND_RE = re.compile(r"`([^`]+)`")


def _plan_files() -> list[Path]:
    return sorted(PLAN_DIR.glob("*.md"))


def _metadata_value(text: str, field: str) -> str | None:
    match = re.search(rf"^{re.escape(field)}:\s*(.+)$", text, flags=re.MULTILINE)
    return match.group(1).strip() if match else None


def _without_generated_timestamp(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.startswith("_Generated "))


def test_plan_directory_contains_only_active_lifecycle_statuses() -> None:
    assert _plan_files(), "docs/plan should contain active component plans"

    for path in _plan_files():
        text = path.read_text(encoding="utf-8")
        status = _metadata_value(text, "Status")
        assert status in ACTIVE_PLAN_STATUSES, (
            f"{path.relative_to(ROOT)} has status {status!r}; terminal plan "
            "statuses belong under docs/archive/, not docs/plan/"
        )


def test_plan_docs_keep_required_operational_shape() -> None:
    for path in _plan_files():
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(ROOT)

        assert _metadata_value(text, "Date"), f"{rel} is missing Date metadata"

        component_scope = _metadata_value(text, "Component scope")
        assert component_scope, f"{rel} is missing Component scope metadata"
        assert "`" in component_scope, f"{rel} should name concrete source paths or commands"

        assert "Verification:" in text, f"{rel} should name verification commands"
        assert TEST_COMMAND_RE.search(text), f"{rel} should include at least one test command"
        assert "## Done Means" in text, f"{rel} should define done criteria"


def test_active_plan_docs_are_listed_in_mkdocs_nav() -> None:
    mkdocs_text = MKDOCS_CONFIG.read_text(encoding="utf-8")

    missing = [
        str(path.relative_to(DOCS_DIR))
        for path in _plan_files()
        if str(path.relative_to(DOCS_DIR)) not in mkdocs_text
    ]
    assert not missing, f"active plan docs missing from mkdocs nav: {missing}"


def test_component_test_entrypoints_cover_active_plans() -> None:
    entrypoints = TEST_ENTRYPOINTS_DOC.read_text(encoding="utf-8")

    missing = [path.name for path in _plan_files() if f"../plan/{path.name}" not in entrypoints]
    assert not missing, f"plans missing from component test entrypoints: {missing}"


def test_plan_pytest_paths_exist() -> None:
    missing: list[str] = []

    for path in _plan_files():
        text = path.read_text(encoding="utf-8")
        for command in BACKTICK_COMMAND_RE.findall(text):
            try:
                parts = shlex.split(command)
            except ValueError:
                continue
            if "pytest" not in parts:
                continue
            for token in parts[parts.index("pytest") + 1 :]:
                if not token.startswith("tests"):
                    continue
                if "*" in token or "?" in token:
                    if not list(ROOT.glob(token)):
                        missing.append(f"{path.relative_to(ROOT)}: {token}")
                elif not (ROOT / token).exists():
                    missing.append(f"{path.relative_to(ROOT)}: {token}")

    assert not missing, f"plan pytest paths do not exist: {missing}"


def test_docs_index_matches_current_docs_tree() -> None:
    from brain.codebase.docs_index import build_docs_index

    expected = _without_generated_timestamp(build_docs_index(DOCS_DIR).to_markdown())
    actual = _without_generated_timestamp(DOCS_INDEX.read_text(encoding="utf-8"))

    assert actual == expected
