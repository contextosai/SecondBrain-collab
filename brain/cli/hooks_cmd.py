"""sb hooks — install Claude Code session hooks for automatic memory injection."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import typer

from brain.cli._factory import console

_HOOKS_DIR = Path.home() / ".config" / "secondbrain" / "hooks"
_CLAUDE_SETTINGS = Path.home() / ".claude" / "settings.json"

# Hook scripts content
_SESSION_START_SH = """\
#!/bin/sh
# SecondBrain SessionStart hook — inject recent memories into context
# Called by Claude Code before each session starts
set -e
SB_CMD="${SB_CMD:-sb}"
$SB_CMD memory query --recent --limit 10 --format context > /tmp/sb_session_context.txt 2>/dev/null || true
if [ -s /tmp/sb_session_context.txt ]; then
    echo "--- SecondBrain Memory Context ---"
    cat /tmp/sb_session_context.txt
    echo "--- End SecondBrain Memory Context ---"
fi
"""  # noqa: E501

_PRE_COMPACT_SH = """\
#!/bin/sh
# SecondBrain PreCompact hook — record compaction event in daily log
set -e
SB_CMD="${SB_CMD:-sb}"
$SB_CMD daily append "Session compacted at $(date -u '+%Y-%m-%dT%H:%M:%SZ')" --section compact 2>/dev/null || true
"""  # noqa: E501

_SESSION_END_SH = """\
#!/bin/sh
# SecondBrain Stop hook — record session end in daily log
set -e
SB_CMD="${SB_CMD:-sb}"
$SB_CMD daily append "Session ended at $(date -u '+%Y-%m-%dT%H:%M:%SZ')" --section session 2>/dev/null || true
"""  # noqa: E501

_HOOK_SCRIPTS = {
    "session_start.sh": _SESSION_START_SH,
    "pre_compact.sh": _PRE_COMPACT_SH,
    "session_end.sh": _SESSION_END_SH,
}

_HOOKS_JSON = {
    "SessionStart": [
        {
            "hooks": [
                {
                    "type": "command",
                    "command": str(_HOOKS_DIR / "session_start.sh"),
                }
            ]
        }
    ],
    "PreCompact": [
        {
            "hooks": [
                {
                    "type": "command",
                    "command": str(_HOOKS_DIR / "pre_compact.sh"),
                }
            ]
        }
    ],
    "Stop": [
        {
            "hooks": [
                {
                    "type": "command",
                    "command": str(_HOOKS_DIR / "session_end.sh"),
                }
            ]
        }
    ],
}


def register(app: typer.Typer) -> None:
    hooks_app = typer.Typer(
        help="Claude Code hooks — auto-inject SecondBrain memory into every session."
    )
    app.add_typer(hooks_app, name="hooks")

    @hooks_app.command("install")
    def install(
        dry_run: bool = typer.Option(False, "--dry-run", help="Preview changes without writing"),
        force: bool = typer.Option(False, "--force", help="Overwrite existing hook scripts"),
    ) -> None:
        """Install SecondBrain hooks into ~/.claude/settings.json.

        Installs three hooks:
          - SessionStart: injects recent memories into context
          - PreCompact:   records compaction event in daily log
          - Stop:         records session end in daily log

        Examples::

            sb hooks install --dry-run
            sb hooks install
        """
        if dry_run:
            console.print("[yellow][DRY RUN] Would write hook scripts:[/yellow]")
            for name in _HOOK_SCRIPTS:
                console.print(f"  {_HOOKS_DIR / name}")
            console.print("\n[yellow][DRY RUN] Would merge into ~/.claude/settings.json:[/yellow]")
            console.print(json.dumps({"hooks": _HOOKS_JSON}, indent=2))
            return

        # Write hook scripts
        _HOOKS_DIR.mkdir(parents=True, exist_ok=True)
        for name, content in _HOOK_SCRIPTS.items():
            path = _HOOKS_DIR / name
            if path.exists() and not force:
                console.print(f"[dim]  {path} already exists (skip)[/dim]")
                continue
            path.write_text(content, encoding="utf-8")
            path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
            console.print(f"[green]  Wrote {path}[/green]")

        # Merge into ~/.claude/settings.json
        _merge_claude_settings({"hooks": _HOOKS_JSON})
        console.print(f"[green]Hooks installed in {_CLAUDE_SETTINGS}[/green]")
        console.print("[dim]Restart Claude Code for hooks to take effect.[/dim]")

    @hooks_app.command("uninstall")
    def uninstall() -> None:
        """Remove SecondBrain hooks from ~/.claude/settings.json.

        Example::

            sb hooks uninstall
        """
        _merge_claude_settings({"hooks": {}}, remove_keys=list(_HOOKS_JSON.keys()))
        console.print("[yellow]SecondBrain hooks removed from settings.json[/yellow]")

    @hooks_app.command("show")
    def show() -> None:
        """Show the current Claude Code hooks configuration.

        Example::

            sb hooks show
        """
        if not _CLAUDE_SETTINGS.exists():
            console.print("[dim]~/.claude/settings.json not found[/dim]")
            return
        data = json.loads(_CLAUDE_SETTINGS.read_text())
        hooks = data.get("hooks", {})
        if not hooks:
            console.print("[dim]No hooks configured.[/dim]")
            return
        console.print(json.dumps({"hooks": hooks}, indent=2))


def _merge_claude_settings(
    patch: dict,
    *,
    remove_keys: list[str] | None = None,
) -> None:
    """Merge a patch dict into ~/.claude/settings.json.

    Existing keys not in the patch are preserved.
    """
    _CLAUDE_SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    data: dict = {}
    if _CLAUDE_SETTINGS.exists():
        try:
            data = json.loads(_CLAUDE_SETTINGS.read_text(encoding="utf-8"))
        except Exception:
            data = {}

    # Deep merge
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(data.get(key), dict):
            data[key].update(value)
        else:
            data[key] = value

    # Remove keys from nested dicts
    if remove_keys:
        for key in remove_keys:
            for section in list(data.values()):
                if isinstance(section, dict):
                    section.pop(key, None)

    _CLAUDE_SETTINGS.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
