"""'/init' command — generate a starter CLAUDE.md for the current project."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from .base import CommandContext


def _detect_project_info(cwd: Path) -> dict[str, str]:
    """Heuristically detect project name, language, and key entry points."""
    info: dict[str, str] = {"name": cwd.name, "lang": "unknown", "entry": ""}

    # Python
    pyproject = cwd / "pyproject.toml"
    if pyproject.exists():
        try:
            text = pyproject.read_text(encoding="utf-8")
            for line in text.splitlines():
                if line.strip().startswith("name"):
                    _, _, v = line.partition("=")
                    info["name"] = v.strip().strip('"').strip("'")
                    break
        except OSError:
            pass
        info["lang"] = "Python"
        # Find main CLI entry
        for pattern in ["src/", "brain/", "app/", info["name"].replace("-", "_") + "/"]:
            if (cwd / pattern.rstrip("/")).is_dir():
                info["entry"] = pattern
                break
    elif (cwd / "package.json").exists():
        try:
            import json

            data = json.loads((cwd / "package.json").read_text(encoding="utf-8"))
            info["name"] = data.get("name", cwd.name)
            info["entry"] = data.get("main", "index.js")
        except Exception:
            pass
        info["lang"] = "TypeScript/JavaScript"
    elif (cwd / "go.mod").exists():
        info["lang"] = "Go"
    elif (cwd / "Cargo.toml").exists():
        info["lang"] = "Rust"
    elif (cwd / "pom.xml").exists() or (cwd / "build.gradle").exists():
        info["lang"] = "Java/Kotlin"

    # Git remote
    try:
        remote = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if remote.returncode == 0:
            info["remote"] = remote.stdout.strip()
    except Exception:
        pass

    # README one-liner
    for readme in ["README.md", "README.rst", "README.txt", "README"]:
        p = cwd / readme
        if p.exists():
            try:
                first_lines = p.read_text(encoding="utf-8").splitlines()
                # Skip title and blank lines, grab first description line
                for line in first_lines[1:]:
                    line = line.strip()
                    if line and not line.startswith("#"):
                        info["summary"] = line[:200]
                        break
            except OSError:
                pass
            break

    return info


def _list_top_dirs(cwd: Path) -> list[str]:
    """Return top-level directories worth documenting."""
    skip = {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        "dist",
        "build",
        ".eggs",
    }
    dirs = [
        d.name
        for d in sorted(cwd.iterdir())
        if d.is_dir() and d.name not in skip and not d.name.startswith(".")
    ]
    return dirs[:12]


def _generate_claude_md(cwd: Path) -> str:
    """Generate a starter CLAUDE.md for the given project directory."""
    info = _detect_project_info(cwd)
    top_dirs = _list_top_dirs(cwd)

    lines = [f"# {info['name']} — Claude Code Guide", ""]

    if info.get("summary"):
        lines += [info["summary"], ""]

    lines += [
        "## Project",
        f"- Language: {info['lang']}",
    ]
    if info.get("remote"):
        lines.append(f"- Remote: {info['remote']}")
    if info.get("entry"):
        lines.append(f"- Entry: `{info['entry']}`")
    lines.append("")

    if top_dirs:
        lines += ["## Directory Layout", ""]
        for d in top_dirs:
            lines.append(f"- `{d}/`")
        lines.append("")

    # Try to detect common commands
    has_make = (cwd / "Makefile").exists()
    has_pytest = (cwd / "pyproject.toml").exists() or (cwd / "pytest.ini").exists()
    has_npm = (cwd / "package.json").exists()

    cmd_lines = []
    if has_make:
        cmd_lines.append("`make help` — list available targets")
    if has_pytest:
        cmd_lines.append("`python -m pytest` — run tests")
    if has_npm:
        cmd_lines.append("`npm test` — run tests")

    if cmd_lines:
        lines += ["## Common Commands", ""]
        for c in cmd_lines:
            lines.append(f"- {c}")
        lines.append("")

    lines += [
        "## Notes",
        "",
        "<!-- Add project-specific guidance for Claude here. -->",
        "<!-- Examples: runtime path, environment variables, known gotchas. -->",
        "",
    ]

    return "\n".join(lines)


class InitCommand:
    """Generate a starter CLAUDE.md for the current project."""

    name = "init"
    aliases: tuple[str, ...] = ()
    help_text = "/init [--force]"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {"--force": None}

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        force = "--force" in tokens
        cwd = Path.cwd()
        target = cwd / "CLAUDE.md"

        if target.exists() and not force:
            ctx.console.print(
                f"[yellow]CLAUDE.md already exists at {target}[/yellow]\n"
                "[dim]Use /init --force to regenerate.[/dim]"
            )
            return False

        ctx.console.print(f"[dim]Analysing {cwd.name}…[/dim]")
        content = _generate_claude_md(cwd)
        target.write_text(content, encoding="utf-8")
        ctx.console.print(
            f"[green]Generated:[/green] {target}\n"
            "[dim]Review and edit it — Claude will read it automatically on the next session.[/dim]"
        )
        return False
