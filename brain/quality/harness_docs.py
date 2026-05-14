"""Docs hygiene checks for agent-operable repositories."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable

from .harness_models import HarnessFinding
from .harness_utils import stable_id

RelPathFn = Callable[[Path], str]


def collect_docs_hygiene(*, repo_root: Path, rel_path: RelPathFn) -> list[dict[str, Any]]:
    """Return agent-operability findings for repo-local docs and plans."""
    out: list[dict[str, Any]] = []
    out.extend(_agents_hygiene(repo_root))
    out.extend(_docs_index_hygiene(repo_root))
    out.extend(_plan_lifecycle_hygiene(repo_root, rel_path))
    return sorted(out, key=lambda item: (str(item.get("category")), str(item.get("path"))))


def docs_hygiene_findings(items: list[dict[str, Any]]) -> list[HarnessFinding]:
    findings: list[HarnessFinding] = []
    for item in items:
        severity = str(item.get("severity") or "warning")
        if severity not in {"info", "warning", "error", "critical"}:
            severity = "warning"
        category = str(item.get("category") or "docs_hygiene")
        path = str(item.get("path") or "docs")
        findings.append(
            HarnessFinding(
                id=stable_id("harness:docs-hygiene", category, path),
                severity=severity,  # type: ignore[arg-type]
                surface="docs",
                role="docs-help",
                title=f"Docs hygiene drift: {category}",
                evidence=item,
                fix_hint=str(
                    item.get("fix_hint")
                    or "Refresh docs/INDEX.md, plan lifecycle metadata, or AGENTS.md routing."
                ),
                gate="BLOCK" if severity == "error" else "HITL",
            )
        )
    return findings


def _agents_hygiene(repo_root: Path) -> list[dict[str, Any]]:
    path = repo_root / "AGENTS.md"
    if not path.is_file():
        return [
            {
                "category": "agents_missing",
                "path": "AGENTS.md",
                "severity": "error",
                "reason": "AGENTS.md is the injected routing table for coding agents",
                "fix_hint": "Restore AGENTS.md with routing links to docs/INDEX.md and contributor workflow docs.",  # noqa: E501
            }
        ]

    text = path.read_text(encoding="utf-8", errors="ignore")
    out: list[dict[str, Any]] = []
    if len(text.splitlines()) > 150:
        out.append(
            {
                "category": "agents_too_large",
                "path": "AGENTS.md",
                "severity": "warning",
                "reason": "AGENTS.md should route agents to indexed docs instead of becoming a manual",  # noqa: E501
                "fix_hint": "Move durable details into docs/ and keep AGENTS.md as a short routing table.",  # noqa: E501
            }
        )
    if "docs/INDEX.md" not in text:
        out.append(
            {
                "category": "agents_missing_docs_index",
                "path": "AGENTS.md",
                "severity": "error",
                "reason": "agents need the generated docs index as their first navigation step",
                "fix_hint": "Add a start-here link to docs/pages-index.md.",
            }
        )
    return out


def _docs_index_hygiene(repo_root: Path) -> list[dict[str, Any]]:
    docs_root = repo_root / "docs"
    index_path = docs_root / "pages-index.md"
    if not docs_root.is_dir():
        return []
    if not index_path.is_file():
        return [
            {
                "category": "docs_index_missing",
                "path": "docs/pages-index.md",
                "severity": "error",
                "reason": "the generated docs index is the repo's progressive-disclosure map",
                "fix_hint": "Run `sb codebase docs-index --write`.",
            }
        ]

    from brain.codebase.docs_index import build_docs_index

    expected = _without_generated_timestamp(build_docs_index(docs_root).to_markdown())
    actual = _without_generated_timestamp(index_path.read_text(encoding="utf-8"))
    if actual == expected:
        return []
    return [
        {
            "category": "docs_index_stale",
            "path": "docs/pages-index.md",
            "severity": "warning",
            "reason": "docs/pages-index.md does not match the current docs tree",
            "fix_hint": "Run `sb codebase docs-index --write` after adding, removing, or renaming docs.",  # noqa: E501
        }
    ]


def _plan_lifecycle_hygiene(repo_root: Path, rel_path: RelPathFn) -> list[dict[str, Any]]:
    docs_root = repo_root / "docs"
    plan_dir = docs_root / "plan"
    if not plan_dir.is_dir():
        return []

    mkdocs_text = _read_text(repo_root / "mkdocs.yml")
    entrypoints_text = _read_text(docs_root / "contributor" / "component-test-entrypoints.md")
    out: list[dict[str, Any]] = []
    for path in sorted(plan_dir.glob("*.md")):
        text = path.read_text(encoding="utf-8", errors="ignore")
        rel = rel_path(path)
        status = _metadata_value(text, "Status")
        if status not in {"proposed", "active"}:
            out.append(_plan_issue(rel, "plan_terminal_status", f"terminal status {status!r}"))
        for issue in _plan_shape_issues(text):
            out.append(_plan_issue(rel, "plan_shape", issue))
        docs_rel = path.relative_to(docs_root).as_posix()
        if docs_rel not in mkdocs_text:
            out.append(_plan_issue(rel, "plan_missing_nav", "missing from mkdocs.yml nav"))
        if f"../plan/{path.name}" not in entrypoints_text:
            out.append(
                _plan_issue(
                    rel,
                    "plan_missing_test_entrypoint",
                    "missing from component-test entrypoints",
                )
            )
    return out


def _plan_shape_issues(text: str) -> list[str]:
    issues: list[str] = []
    if not _metadata_value(text, "Date"):
        issues.append("missing Date metadata")
    component_scope = _metadata_value(text, "Component scope")
    if not component_scope:
        issues.append("missing Component scope metadata")
    elif "`" not in component_scope:
        issues.append("Component scope should name concrete source paths or commands")
    if "Verification:" not in text:
        issues.append("missing Verification section")
    elif not _TEST_COMMAND_RE.search(text):
        issues.append("Verification should include a test command")
    if "## Done Means" not in text:
        issues.append("missing Done Means criteria")
    return issues


def _plan_issue(path: str, category: str, reason: str) -> dict[str, Any]:
    return {
        "category": category,
        "path": path,
        "severity": "error" if category == "plan_terminal_status" else "warning",
        "reason": reason,
        "fix_hint": "Follow docs/contributor/plan-lifecycle.md or archive the plan if complete.",
    }


_TEST_COMMAND_RE = re.compile(
    r"\b(pytest|npm run test|xcodebuild\b.*\btest|go test|make test[-\w]*)\b"
)


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _metadata_value(text: str, field: str) -> str | None:
    match = re.search(rf"^{re.escape(field)}:\s*(.+)$", text, flags=re.MULTILINE)
    return match.group(1).strip() if match else None


def _without_generated_timestamp(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.startswith("_Generated "))
