"""CLI commands for auto-generating reference docs from live registries.

Commands:
    sb docs cli-reference    — render docs/reference/cli.md from cli_schema.json
    sb docs providers        — render docs/reference/providers.md from provider registry
    sb docs decisions        — render docs/reference/decisions.md from namespace catalog
    sb docs all              — run all generators (cli, providers, decisions) and
                                refresh skills + pages-index alongside them
    sb docs check            — diff each generator's current output against the
                                committed file; exit non-zero on drift (CI hook)

Each generator produces deterministic output (no timestamps inside the body) so
``sb docs check`` can rely on byte-equal comparison.
"""

from __future__ import annotations

import json
from io import StringIO
from pathlib import Path

import typer
from rich.console import Console

_rc = Console()


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _docs_root() -> Path:
    return _repo_root() / "docs"


def _cli_schema_path() -> Path:
    return _repo_root() / "brain" / "ui_schema" / "cli_schema.json"


# ---------------------------------------------------------------------------
# CLI reference
# ---------------------------------------------------------------------------


def render_cli_reference(schema_path: Path | None = None) -> str:
    """Render the full CLI reference as Markdown from the cli_schema.json."""
    schema_path = schema_path or _cli_schema_path()
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    commands = schema.get("commands", [])

    # Group by top-level command family (path[1] when path[0] == "sb")
    groups: dict[str, list[dict]] = {}
    for cmd in commands:
        if cmd.get("hidden"):
            continue
        path = cmd.get("path") or []
        if len(path) < 2:
            continue  # skip the root "sb" command itself
        groups.setdefault(path[1], []).append(cmd)

    out = StringIO()
    out.write("# CLI Reference\n\n")
    out.write(
        "**Auto-generated from `brain/ui_schema/cli_schema.json` "
        "via `sb docs cli-reference --write`. Do not hand-edit.**\n\n"
    )
    out.write("Regenerate with `sb docs cli-reference --write` (or `make docs-reference`).\n\n")
    out.write(f"Total commands documented: {sum(len(v) for v in groups.values())}.\n\n")

    out.write("## Command families\n\n")
    for family in sorted(groups):
        out.write(f"- [`sb {family}`](#sb-{family})\n")
    out.write("\n---\n\n")

    for family in sorted(groups):
        out.write(f"## `sb {family}`\n\n")
        # Family-level description: take the first command at depth 2
        family_cmds = sorted(groups[family], key=lambda c: c.get("path", []))
        head = next((c for c in family_cmds if len(c.get("path", [])) == 2), None)
        if head and head.get("description"):
            out.write(head["description"].strip().splitlines()[0] + "\n\n")

        for cmd in family_cmds:
            path = cmd.get("path") or []
            if len(path) < 3:
                continue  # the depth-2 entry was already used as the family blurb
            cmd_str = " ".join(path)
            out.write(f"### `{cmd_str}`\n\n")
            desc = (cmd.get("description") or "").strip()
            if desc:
                out.write(desc.splitlines()[0] + "\n\n")
            args = cmd.get("arguments") or []
            flags = cmd.get("flags") or []
            if args:
                out.write("**Arguments:**\n\n")
                for a in args:
                    name = a.get("name") or "?"
                    help_ = (a.get("help") or "").strip()
                    required = " (required)" if a.get("required") else ""
                    out.write(
                        f"- `{name}`{required} — {help_}\n" if help_ else f"- `{name}`{required}\n"
                    )
                out.write("\n")
            if flags:
                out.write("**Flags:**\n\n")
                for f in flags:
                    flag_names = ", ".join(f.get("flags") or [])
                    if not flag_names:
                        continue
                    if flag_names in {"--help"}:
                        continue
                    if flag_names in {"--install-completion", "--show-completion"}:
                        continue
                    help_ = (f.get("help") or "").strip()
                    if help_:
                        out.write(f"- `{flag_names}` — {help_}\n")
                    else:
                        out.write(f"- `{flag_names}`\n")
                out.write("\n")
        out.write("\n")
    return out.getvalue()


# ---------------------------------------------------------------------------
# Providers reference
# ---------------------------------------------------------------------------


def render_providers() -> str:
    """Render the provider registry as a Markdown reference table."""
    from brain.providers.provider_registry import provider_specs

    specs = provider_specs()
    out = StringIO()
    out.write("# Providers\n\n")
    out.write(
        "**Auto-generated from `brain.providers.provider_registry` "
        "via `sb docs providers --write`. Do not hand-edit.**\n\n"
    )
    out.write("Regenerate with `sb docs providers --write` (or `make docs-reference`).\n\n")
    out.write(
        "Each provider here is a registered backend the runtime can route to. "
        "See [How-to → Provider keys](../how-to/provider-keys.md) for setup.\n\n"
    )

    out.write(
        "| Name | Family | Default model | API key env | Model env | Discovery | Self-model |\n"
    )
    out.write("| --- | --- | --- | --- | --- | --- | --- |\n")
    for name in sorted(specs):
        spec = specs[name]
        api_key = f"`{spec.api_key_env}`" if spec.api_key_env else "—"
        if spec.api_key_optional and spec.api_key_env:
            api_key += " *(optional)*"
        model_env = f"`{spec.model_env}`" if spec.model_env else "—"
        default_model = f"`{spec.default_model}`" if spec.default_model else "—"
        discovery = "yes" if spec.supports_model_discovery else "no"
        self_model = "yes" if spec.self_model_provider else "no"
        out.write(
            f"| `{spec.name}` | `{spec.family}` | {default_model} | {api_key} | "
            f"{model_env} | {discovery} | {self_model} |\n"
        )
    out.write("\n")

    out.write("## Field meanings\n\n")
    out.write("- **Family** — provider family (e.g. `openai`, `anthropic`, `local`).\n")
    out.write("- **Default model** — what the provider uses if no `--model` is passed.\n")
    out.write(
        "- **API key env** — the environment variable that holds credentials. "
        "*(optional)* providers run without one (typically self-hosted).\n"
    )
    out.write("- **Model env** — overrides the default model per-process.\n")
    out.write(
        "- **Discovery** — `yes` if the provider can list available models programmatically.\n"
    )
    out.write(
        "- **Self-model** — `yes` if the provider manages its own model selection "
        "(env vars / local defaults), so passing a tier model name is wrong.\n"
    )
    return out.getvalue()


# ---------------------------------------------------------------------------
# Decisions reference
# ---------------------------------------------------------------------------


def render_decisions() -> str:
    """Render the decision-namespace registry as a Markdown reference."""
    from brain.decisions.namespace import list_namespaces

    namespaces = list_namespaces()
    total_keys = sum(len(keys) for keys in namespaces.values())

    out = StringIO()
    out.write("# Decision Namespaces\n\n")
    out.write(
        "**Auto-generated from `brain.decisions.namespace.DECISION_NAMESPACES` "
        "via `sb docs decisions --write`. Do not hand-edit.**\n\n"
    )
    out.write("Regenerate with `sb docs decisions --write` (or `make docs-reference`).\n\n")
    out.write(
        "SecondBrain records typed decisions against a canonical key registry. "
        "Keys are dot-separated (`a.b.c`) and grouped by domain. "
        f"Currently {total_keys} keys across {len(namespaces)} namespaces.\n\n"
    )
    out.write(
        "Adding a new key requires updating "
        "`brain/decisions/namespace.py::DECISION_NAMESPACES` and regenerating "
        "this page (`make docs-reference`).\n\n"
    )

    for namespace in sorted(namespaces):
        keys = sorted(namespaces[namespace])
        out.write(f"## `{namespace}`\n\n")
        out.write(f"{len(keys)} keys.\n\n")
        for key in keys:
            out.write(f"- `{key}`\n")
        out.write("\n")
    return out.getvalue()


# ---------------------------------------------------------------------------
# Writers + check
# ---------------------------------------------------------------------------


_REFERENCE_TARGETS = {
    "cli": ("docs/reference/cli.md", render_cli_reference),
    "providers": ("docs/reference/providers.md", render_providers),
    "decisions": ("docs/reference/decisions.md", render_decisions),
}


def _write(target_rel: str, content: str) -> Path:
    path = _repo_root() / target_rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _diff_summary(name: str, expected: str, actual: str) -> str:
    """One-line drift summary for the check command."""
    if expected == actual:
        return f"  ✓ {name}: in sync"
    e_lines = expected.splitlines()
    a_lines = actual.splitlines()
    return (
        f"  ✗ {name}: drift "
        f"(expected {len(e_lines)} lines, got {len(a_lines)}). "
        f"Run `sb docs {name} --write` (or `make docs-reference`)."
    )


def register(app: typer.Typer) -> None:
    @app.command("cli-reference")
    def cli_reference_cmd(
        write: bool = typer.Option(
            False, "--write", help="Write to docs/reference/cli.md (else stdout)."
        ),
    ) -> None:
        """Render the full `sb` CLI reference from the live cli_schema.json."""
        content = render_cli_reference()
        if write:
            path = _write(_REFERENCE_TARGETS["cli"][0], content)
            _rc.print(f"wrote {path}")
        else:
            typer.echo(content)

    @app.command("providers")
    def providers_cmd(
        write: bool = typer.Option(
            False, "--write", help="Write to docs/reference/providers.md (else stdout)."
        ),
    ) -> None:
        """Render the provider registry as a Markdown reference."""
        content = render_providers()
        if write:
            path = _write(_REFERENCE_TARGETS["providers"][0], content)
            _rc.print(f"wrote {path}")
        else:
            typer.echo(content)

    @app.command("decisions")
    def decisions_cmd(
        write: bool = typer.Option(
            False, "--write", help="Write to docs/reference/decisions.md (else stdout)."
        ),
    ) -> None:
        """Render the decision-namespace registry as a Markdown reference."""
        content = render_decisions()
        if write:
            path = _write(_REFERENCE_TARGETS["decisions"][0], content)
            _rc.print(f"wrote {path}")
        else:
            typer.echo(content)

    @app.command("all")
    def all_cmd(
        write: bool = typer.Option(
            True,
            "--write/--no-write",
            help="Write generated docs to disk (default: yes).",
        ),
    ) -> None:
        """Run every reference-doc generator (cli + providers + decisions)
        plus refresh skills and pages-index in one go."""
        if not write:
            for name, (target, renderer) in _REFERENCE_TARGETS.items():
                _rc.print(f"--- {target} ---")
                typer.echo(renderer())
            return
        for name, (target, renderer) in _REFERENCE_TARGETS.items():
            path = _write(target, renderer())
            _rc.print(f"wrote {path}")
        # Refresh the alphabetical pages-index so it picks up any new generated pages.
        try:
            from brain.codebase.docs_index import write_docs_index

            idx_path = write_docs_index(_docs_root())
            _rc.print(f"wrote {idx_path}")
        except Exception as exc:  # pragma: no cover — defensive
            _rc.print(f"[yellow]warn: could not refresh pages-index: {exc}[/yellow]")
        _rc.print(
            "\n[dim]skills reference: run `sb skills docs-write` "
            "separately — its scan needs explicit skill roots.[/dim]"
        )

    @app.command("check")
    def check_cmd() -> None:
        """Diff each generator's output against the committed file. Exits 1 on drift.

        This is the CI hook — a PR that adds a CLI command, registers a provider, or
        introduces a decision key without regenerating the reference pages will fail
        this check.
        """
        any_drift = False
        for name, (target, renderer) in _REFERENCE_TARGETS.items():
            path = _repo_root() / target
            expected = renderer()
            actual = path.read_text(encoding="utf-8") if path.is_file() else ""
            if expected != actual:
                any_drift = True
            _rc.print(_diff_summary(name, expected, actual))
        if any_drift:
            _rc.print("\n[red]docs check FAILED[/red] — run `make docs-reference`.")
            raise typer.Exit(code=1)
        _rc.print("\n[green]docs check OK[/green]")
