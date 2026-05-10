"""User-defined slash commands loaded from TOML files.

Two scopes are scanned at startup:
  - User-scoped:    ~/.config/secondbrain/commands/**/*.toml
  - Project-scoped: .sb/commands/**/*.toml  (relative to cwd)

Minimal TOML format:
    description = "Do something useful"
    prompt = "Summarise recent changes: {{args}}"

Supported template expansions:
  {{args}}    — everything typed after the command name, space-joined
  !{cmd}      — replaced with stdout of shell command `cmd`

Directory structure → namespaced command:
  git/commit.toml  →  /git:commit
  review.toml      →  /review-user  (prefix avoids clashing built-ins)
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

_TEMPLATE_RE = re.compile(r"!{([^}]+)}")


def _expand_shell(text: str) -> str:
    """Replace !{cmd} occurrences with shell stdout."""

    def _run(m: re.Match) -> str:
        cmd = m.group(1).strip()
        try:
            result = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=10)
            if result.returncode != 0:
                return f"[shell-error: {cmd}]"
            return result.stdout.strip()
        except Exception:
            return f"[shell-error: {cmd}]"

    return _TEMPLATE_RE.sub(_run, text)


def _build_name(path: Path, root: Path) -> str:
    """Convert a TOML file path to a slash-command name.

    Examples:
        root/review.toml           →  review
        root/git/commit.toml       →  git:commit
        root/my great cmd.toml     →  my-great-cmd
    """
    rel = path.relative_to(root).with_suffix("")
    parts = list(rel.parts)
    name = ":".join(parts)
    # Sanitise: spaces/underscores → hyphens, lowercase
    name = re.sub(r"[\s_]+", "-", name).lower()
    return name


class UserDefinedCommand:
    """A slash command backed by a user TOML file."""

    def __init__(self, name: str, prompt_template: str, description: str, source: Path) -> None:
        self.name = name
        self.aliases: tuple[str, ...] = ()
        self._prompt_template = prompt_template
        self._description = description
        self._source = source

    @property
    def help_text(self) -> str:
        return f"/{self.name} [args…]  — {self._description or 'user command'}"

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: Any) -> bool:
        args = " ".join(tokens[1:])
        prompt = self._prompt_template.replace("{{args}}", args)
        prompt = _expand_shell(prompt)

        if not prompt.strip():
            ctx.console.print("[red]User command produced an empty prompt.[/red]")
            return False

        # Inject as a user turn through the transport so it goes through the
        # full LLM pipeline (retrieval, tool-calling, antahkarana, etc.).
        repl = getattr(ctx, "repl", None)
        if repl is None:
            ctx.console.print("[red]No REPL reference; cannot execute user command.[/red]")
            return False

        # Delegate to the REPL's _run_turn helper directly.
        repl._run_user_command_prompt(prompt, state)
        return False


def _parse_toml_simple(path: Path) -> dict[str, str]:
    """Minimal TOML parser for the subset we need (key = "value" lines only)."""
    data: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return data
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, _, rest = line.partition("=")
        key = key.strip()
        rest = rest.strip()
        # Handle triple-quoted multiline strings as a single-line concat
        if rest.startswith('"""'):
            # Collect until closing """
            inner = rest[3:]
            if inner.endswith('"""'):
                inner = inner[:-3]
            data[key] = inner.replace("\\n", "\n")
        elif rest.startswith('"') and rest.endswith('"'):
            data[key] = rest[1:-1]
        else:
            data[key] = rest
    return data


def _load_toml_with_multiline(path: Path) -> dict[str, str]:
    """Better TOML reader that handles triple-quoted multiline values."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}

    data: dict[str, str] = {}
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if not line or line.startswith("#") or "=" not in line:
            i += 1
            continue
        key, _, rest = line.partition("=")
        key = key.strip()
        rest = rest.strip()
        if rest.startswith('"""'):
            # Collect multi-line triple-quoted string
            body = rest[3:]
            parts = [body]
            if '"""' in body:
                # Closed on the same line
                idx = body.index('"""')
                data[key] = body[:idx]
                i += 1
                continue
            i += 1
            while i < len(lines):
                seg = lines[i]
                if '"""' in seg:
                    parts.append(seg[: seg.index('"""')])
                    break
                parts.append(seg)
                i += 1
            data[key] = "\n".join(parts)
        elif rest.startswith('"') and rest.endswith('"') and len(rest) >= 2:
            data[key] = rest[1:-1]
        else:
            data[key] = rest
        i += 1
    return data


def load_user_commands(settings: Any, cwd: Path | None = None) -> list[UserDefinedCommand]:
    """Scan user-scoped and project-scoped TOML command files."""
    roots: list[tuple[Path, str]] = []

    # User-scoped: ~/.config/secondbrain/commands/
    user_root = Path.home() / ".config" / "secondbrain" / "commands"
    if user_root.is_dir():
        roots.append((user_root, "user"))

    # Project-scoped: .sb/commands/ relative to cwd
    project_root = (cwd or Path.cwd()) / ".sb" / "commands"
    if project_root.is_dir():
        roots.append((project_root, "project"))

    commands: list[UserDefinedCommand] = []
    seen_names: set[str] = set()

    for root, scope in roots:
        for toml_path in sorted(root.rglob("*.toml")):
            data = _load_toml_with_multiline(toml_path)
            prompt_template = data.get("prompt", "").strip()
            if not prompt_template:
                continue
            description = data.get("description", "").strip()
            name = _build_name(toml_path, root)
            if not name:
                continue
            # Avoid clashing with built-in commands by skipping if same name
            # (project-scoped wins over user-scoped for same name)
            if name in seen_names:
                continue
            seen_names.add(name)
            commands.append(
                UserDefinedCommand(
                    name=name,
                    prompt_template=prompt_template,
                    description=description,
                    source=toml_path,
                )
            )

    return commands
