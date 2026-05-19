"""Generate a machine-readable schema of the ``sb`` CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import click
from typer.main import get_command

CLI_SCHEMA_PATH = Path(__file__).resolve().parent / "cli_schema.json"
_SCHEMA_VERSION = 2
_READ_ONLY_KEYWORDS = {
    "doctor",
    "health",
    "list",
    "show",
    "stats",
    "status",
    "diff",
    "search",
    "query",
    "inspect",
    "models",
    "permissions",
    "version",
    "versions",
}
_SIDE_EFFECT_KEYWORDS = {
    "ingest",
    "init",
    "set",
    "edit",
    "run",
    "chat",
    "ask",
    "plan",
    "resume",
    "approve",
    "deny",
    "book",
    "monitor",
    "seed",
    "create",
    "delete",
    "remove",
    "promote",
    "enqueue",
    "sync",
    "reindex",
    "replay",
    "import",
    "export",
    "write",
    "redact",
    "forget",
}

_READ_ONLY_PATH_OVERRIDES = {
    ("agent-identity", "trace"),
    ("memory", "stats"),
    ("projects", "context-audit"),
    ("travel", "plan"),
}

_SIDE_EFFECT_PATH_OVERRIDES: set[tuple[str, ...]] = set()


_REPO_ROOT = Path(__file__).resolve().parents[2]


def _normalize_path_default(value: Path) -> str:
    """Render a Path default without baking the schema-gen machine's cwd.

    Paths inside the repo become relative ("." for the repo root, "docs" for
    "<repo>/docs", etc.) so the generated schema is portable.
    """

    resolved = value.resolve() if value.is_absolute() else (Path.cwd() / value).resolve()
    try:
        rel = resolved.relative_to(_REPO_ROOT)
    except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return str(value)
    rel_str = rel.as_posix()
    return "." if rel_str in ("", ".") else rel_str


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Path):
        return _normalize_path_default(value)
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    return str(value)


def _param_type_name(param: click.Parameter) -> str:
    if hasattr(param, "type") and getattr(param, "type") is not None:
        type_name = getattr(param.type, "name", None)
        if isinstance(type_name, str) and type_name:
            return type_name
        return param.type.__class__.__name__.lower()
    return "unknown"


def _option_payload(param: click.Option) -> dict[str, Any]:
    choices: list[str] = []
    option_type = getattr(param, "type", None)
    if isinstance(option_type, click.Choice):
        choices = [str(choice) for choice in option_type.choices]

    # Always-present core fields
    payload: dict[str, Any] = {
        "name": str(param.name or ""),
        "flags": [str(flag) for flag in [*param.opts, *param.secondary_opts]],
        "required": bool(param.required),
        "help": str(param.help or ""),
        "default": _json_safe(param.default),
        "type": _param_type_name(param),
    }

    # Conditionally emit non-default fields to keep the schema compact
    if choices:
        payload["choices"] = choices
    if int(param.nargs) != 1:
        payload["nargs"] = int(param.nargs)
    if bool(getattr(param, "multiple", False)):
        payload["multiple"] = True
    if bool(getattr(param, "is_bool_flag", False)):
        payload["is_bool_flag"] = True
    if bool(getattr(param, "is_flag", False)):
        payload["is_flag"] = True
    if bool(getattr(param, "count", False)):
        payload["count"] = True
    if bool(param.hidden):
        payload["hidden"] = True
    envvar = _json_safe(param.envvar)
    if envvar is not None:
        payload["envvar"] = envvar

    return payload


def _argument_payload(param: click.Argument) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "name": str(param.name or ""),
        "required": bool(param.required),
        "type": _param_type_name(param),
    }
    default = _json_safe(param.default)
    if default is not None:
        payload["default"] = default
    if int(param.nargs) != 1:
        payload["nargs"] = int(param.nargs)
    return payload


def _classify_effect(path_tokens: list[str], command: click.Command) -> str:
    path_key = tuple(token.lower() for token in path_tokens)
    if path_key in _SIDE_EFFECT_PATH_OVERRIDES:
        return "side_effecting"
    if path_key in _READ_ONLY_PATH_OVERRIDES:
        return "read_only"

    lowered = {token.lower() for token in path_tokens}
    if lowered & _SIDE_EFFECT_KEYWORDS:
        return "side_effecting"
    if lowered & _READ_ONLY_KEYWORDS:
        return "read_only"

    for param in command.params:
        if isinstance(param, click.Option):
            names = {flag.lower() for flag in [*param.opts, *param.secondary_opts]}
            if {"--yes", "--force", "--write", "--apply", "--delete", "--redact"} & names:
                return "side_effecting"

    if isinstance(command, click.Group):
        return "read_only"
    return "side_effecting"


def generate_cli_schema() -> dict[str, Any]:
    """Generate deterministic schema data for the ``sb`` command tree."""
    from brain.cli import app as cli_app

    root = get_command(cli_app)
    if not isinstance(root, click.Command):  # pragma: no cover - defensive typing
        raise RuntimeError("Unable to resolve root Click command for sb CLI.")

    commands: list[dict[str, Any]] = []

    def walk(path_tokens: list[str], command: click.Command) -> None:
        options = []
        arguments = []
        for param in command.params:
            if isinstance(param, click.Option):
                options.append(_option_payload(param))
            elif isinstance(param, click.Argument):
                arguments.append(_argument_payload(param))

        subcommands: list[str] = []
        if isinstance(command, click.Group):
            subcommands = sorted(command.commands.keys())

        path = ["sb", *path_tokens]
        commands.append(
            {
                "path": path,
                "path_str": " ".join(path),
                "kind": "group" if isinstance(command, click.Group) else "command",
                "description": str(command.help or command.short_help or ""),
                "arguments": arguments,
                "flags": options,
                "subcommands": subcommands,
                "hidden": bool(getattr(command, "hidden", False)),
                "effect": _classify_effect(path_tokens, command),
            }
        )

        if isinstance(command, click.Group):
            for child_name in subcommands:
                walk([*path_tokens, child_name], command.commands[child_name])

    walk([], root)
    commands.sort(key=lambda item: item["path_str"])

    return {
        "schema_version": _SCHEMA_VERSION,
        "root_command": "sb",
        "commands": commands,
        "stats": {
            "groups": sum(1 for item in commands if item["kind"] == "group"),
            "commands": sum(1 for item in commands if item["kind"] == "command"),
            "total": len(commands),
        },
    }


def write_cli_schema(path: Path | None = None) -> Path:
    """Generate and write the schema to disk."""
    destination = path or CLI_SCHEMA_PATH
    destination.parent.mkdir(parents=True, exist_ok=True)
    payload = generate_cli_schema()
    destination.write_text(
        json.dumps(payload, indent=2, ensure_ascii=True, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return destination


def load_cli_schema(path: Path | None = None) -> dict[str, Any]:
    """Load a schema from disk."""
    source = path or CLI_SCHEMA_PATH
    return json.loads(source.read_text(encoding="utf-8"))
