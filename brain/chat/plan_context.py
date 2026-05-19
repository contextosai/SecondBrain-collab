"""Read-only repository grounding for chat plan mode."""

from __future__ import annotations

import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Iterable

MAX_PLAN_CONTEXT_CHARS = 10_000
MAX_CONTEXT_FILES = 28

_PLAN_APPLY_FILES = (
    "brain/chat/modes.py",
    "brain/chat/print_mode.py",
    "brain/chat/repl.py",
    "brain/cli/chat.py",
    "brain/agent/tools.py",
    "brain/serve/chat_runtime.py",
    "brain/serve/models.py",
    "brain/runtime/contracts.py",
    "brain/superpowers/worker_policy.yaml",
    "serve-ui/src/lib/chat.ts",
    "serve-ui/src/pages/ChatPage.tsx",
    "serve-ui/src/pages/ChatPage.test.tsx",
    "serve-ui/src/types.ts",
    "tests/chat/test_chat_modes.py",
    "tests/infra/test_serve_api.py",
    "tests/infra/test_prompts.py",
    "docs/guides/chat.md",
    "docs/reference/cli.md",
)

_PROVIDER_FILES = (
    "brain/providers/provider_registry.py",
    "brain/providers/model_catalog.py",
    "brain/providers/cost.py",
    "brain/runtime/provider_diagnostics.py",
    "brain/config_types_runtime.py",
    "tests/providers/test_provider_registry_integration.py",
    "tests/providers/test_providers_cost.py",
    "docs/reference/providers.md",
    "docs/getting-started/provider-keys.md",
)

_ANCHORS = (
    "conversation_mode",
    "apply_plan_id",
    "ChatPlanArtifact",
    "plan_artifact",
    "plan_applied",
    "STREAM_EVENT_TYPES",
    "CHAT_STREAM_EVENT_TYPES",
    "HANDLED_EVENT_TYPES",
    "worker_policy",
    "approval_mode",
    "PermissionMode.PLAN",
    "read_only",
    "/apply",
    "/plan",
)


def build_plan_grounding_context(
    *,
    goal: str,
    cwd: str | Path | None = None,
    max_chars: int = MAX_PLAN_CONTEXT_CHARS,
) -> str | None:
    """Build a compact read-only repo snapshot for plan-mode turns.

    The plan-mode prompt says the model should gather context, but non-interactive
    turns can still answer from generic assumptions if the model chooses not to
    call read tools. This context is deliberately deterministic and read-only:
    it inspects git metadata, existing paths, and small file summaries without
    mutating local state or calling external services.
    """

    root = _repo_root(Path(cwd or Path.cwd()))
    if root is None:
        return None

    files = _discover_relevant_files(root=root, goal=goal)
    commands = _validation_commands(root=root, files=files)

    lines: list[str] = [
        "[Read-only repository context for plan mode]",
        "Use this gathered context before writing the plan. Cite actual files and commands from this block. Do not guess paths; say unknown when context is missing.",  # noqa: E501
        "This context is independent of the active LLM provider; do not assume local-provider mode unless the prompt or session state explicitly says so.",  # noqa: E501
        f"Repository root: {root}",
    ]

    git_snapshot = _git_snapshot(root)
    if git_snapshot:
        lines.extend(("", "Git snapshot:", git_snapshot))

    if files:
        lines.append("")
        lines.append("Relevant files found:")
        for rel_path in files:
            lines.append(_file_summary(root, rel_path))

    if commands:
        lines.extend(("", "Known-valid validation commands:"))
        lines.extend(f"- {command}" for command in commands)

    lines.extend(
        (
            "",
            "Plan/Apply safety checks to consider when relevant:",
            "- Plan mode must resolve to permission_mode=plan and approval_mode=read_only.",
            "- Plan mode must hide write-only tools and constrain mixed tools to read-only/suggest behavior.",  # noqa: E501
            "- Apply/Execute must use a saved apply_plan_id when requested and default to supervised ask/safe execution.",  # noqa: E501
            "- `/apply [plan_id]` must execute the latest or selected saved plan; missing plan ids must not silently mutate as an implicit plan.",  # noqa: E501
            "- Plan artifacts should include plan_id, goal, summary, steps, expected_changes, workers, verification, risks, and assumptions.",  # noqa: E501
            "- Text, JSON, stream-json, and codex-json outputs should expose plan artifacts consistently enough for automation.",  # noqa: E501
            "- Chat stream events must stay in sync across backend contracts, /stream-events, reduceStreamEvent, and ChatPage rendering.",  # noqa: E501
            "- Codex/Claude parity checks should cover the mode banner, artifact rendering, Apply affordance, JSON events, resume behavior, and approval gates.",  # noqa: E501
            "- Worker usage during Apply must follow brain/superpowers/worker_policy.yaml and report status, write_status, changed_files, approval mode, and bridge events.",  # noqa: E501
            "- If main already matches origin/main, avoid `git diff origin/main` for reviewing this change; use `git show --stat --oneline HEAD` or `git diff HEAD~1 HEAD -- <files>` instead.",  # noqa: E501
        )
    )

    context = "\n".join(lines).strip()
    if len(context) <= max_chars:
        return context
    return context[: max_chars - 80].rstrip() + "\n... [plan context truncated]"


def _repo_root(cwd: Path) -> Path | None:
    try:
        start = cwd.resolve()
    except OSError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return None
    if not start.exists():
        return None
    git_root = _run(["git", "rev-parse", "--show-toplevel"], cwd=start)
    if git_root:
        return Path(git_root.splitlines()[0]).resolve()
    return start


def _discover_relevant_files(*, root: Path, goal: str) -> list[str]:
    discovered: list[str] = []
    lowered = goal.lower()

    discovered.extend(_paths_from_goal(root, goal))
    discovered.extend(_changed_files(root))

    if any(token in lowered for token in ("chat", "plan", "apply", "execute", "codex", "claude")):
        discovered.extend(_PLAN_APPLY_FILES)
    if any(token in lowered for token in ("provider", "model", "openai", "anthropic", "gemini")):
        discovered.extend(_PROVIDER_FILES)

    if len(discovered) < 8 and any(token in lowered for token in ("plan", "apply", "chat")):
        discovered.extend(
            _rg_files(root, "conversation_mode|apply_plan_id|plan_artifact|plan_applied")
        )

    existing = [path for path in _dedupe(discovered) if _safe_existing_file(root, path)]
    return existing[:MAX_CONTEXT_FILES]


def _paths_from_goal(root: Path, goal: str) -> list[str]:
    paths: list[str] = []
    for match in re.findall(r"(?<![\w.-])(?:[\w.-]+/)+[\w.@:+-]+", goal):
        candidate = match.strip("`'\".,;:()[]{}")
        if _safe_existing_file(root, candidate):
            paths.append(candidate)
    return paths


def _changed_files(root: Path) -> list[str]:
    files: list[str] = []
    status = _run(["git", "status", "--porcelain"], cwd=root)
    if status:
        for line in status.splitlines():
            path = line[3:].strip()
            if " -> " in path:
                path = path.rsplit(" -> ", 1)[-1]
            if path:
                files.append(path)
    if files:
        return files

    # Clean post-merge/post-commit review turns should still see the files that
    # just changed, otherwise the model tends to invent generic filenames.
    last_commit_files = _run(["git", "diff", "--name-only", "HEAD~1", "HEAD"], cwd=root)
    if last_commit_files:
        files.extend(line.strip() for line in last_commit_files.splitlines() if line.strip())
    return files


def _rg_files(root: Path, pattern: str) -> list[str]:
    if shutil.which("rg") is None:
        return []
    output = _run(
        [
            "rg",
            "-l",
            pattern,
            "brain",
            "tests",
            "serve-ui/src",
            "docs",
        ],
        cwd=root,
        timeout_s=3.0,
    )
    if not output:
        return []
    return [line.strip() for line in output.splitlines() if line.strip()]


def _git_snapshot(root: Path) -> str:
    parts: list[str] = []
    for command in (
        ["git", "status", "--short", "--branch"],
        ["git", "log", "--oneline", "-1", "--decorate"],
    ):
        output = _run(command, cwd=root)
        if output:
            parts.append(output)
    return "\n".join(parts).strip()


def _file_summary(root: Path, rel_path: str) -> str:
    path = root / rel_path
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return f"- {rel_path}"

    split = text.splitlines()
    matches: list[str] = []
    for index, line in enumerate(split, start=1):
        stripped = line.strip()
        if not stripped:
            continue
        if any(anchor in stripped for anchor in _ANCHORS):
            matches.append(f"L{index}: {stripped[:120]}")
        if len(matches) >= 4:
            break

    suffix = f" ({len(split)} lines)"
    if matches:
        suffix += "; " + " | ".join(matches)
    return f"- {rel_path}{suffix}"


def _validation_commands(*, root: Path, files: list[str]) -> list[str]:
    commands: list[str] = ["git status --short --branch", "git diff --check"]
    if files:
        quoted = " ".join(shlex.quote(path) for path in files[:10])
        commands.extend(
            [
                f"git diff -- {quoted}",
                f"git diff HEAD~1 HEAD -- {quoted}",
                "git show --stat --oneline HEAD",
            ]
        )

    python_tests: list[str] = []
    for test_path in (
        "tests/chat/test_chat_modes.py",
        "tests/infra/test_serve_api.py::test_serve_chat_plan_artifact_and_apply_plan_id",
        "tests/infra/test_serve_api.py::test_serve_chat_streams_plan_artifact_and_plan_applied",
        "tests/providers/test_provider_registry_integration.py::test_provider_registry_defaults_to_current_high_capability_models",
        "tests/providers/test_provider_registry_integration.py::test_provider_diagnostics_report_current_default_context_limits",
    ):
        file_part = test_path.split("::", 1)[0]
        if (root / file_part).exists():
            python_tests.append(test_path)
    if python_tests:
        commands.append(".venv/bin/python -m pytest -q " + " ".join(python_tests))

    python_files = [path for path in files if path.endswith(".py")]
    if python_files:
        quoted_py = " ".join(shlex.quote(path) for path in python_files[:16])
        commands.append(f"uv run ruff format --check {quoted_py}")
        commands.append(f"uv run ruff check {quoted_py}")

    if (root / "serve-ui/src/pages/ChatPage.test.tsx").exists():
        commands.append("cd serve-ui && npm run test -- ChatPage.test.tsx")
    return _dedupe(commands)


def _safe_existing_file(root: Path, rel_path: str) -> bool:
    if not rel_path or rel_path.startswith(("/", "~")):
        return False
    try:
        resolved = (root / rel_path).resolve()
        resolved.relative_to(root.resolve())
    except (OSError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return False
    return resolved.is_file()


def _run(command: list[str], *, cwd: Path, timeout_s: float = 2.0) -> str:
    try:
        completed = subprocess.run(
            command,
            cwd=str(cwd),
            text=True,
            capture_output=True,
            timeout=timeout_s,
            check=False,
        )
    except (
        OSError,
        subprocess.TimeoutExpired,
    ):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return ""
    if completed.returncode != 0:
        return ""
    return completed.stdout.strip()


def _dedupe(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        normalized = str(item or "").strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        result.append(normalized)
    return result
