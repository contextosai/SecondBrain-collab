"""``sb config`` — configuration inspection and editing."""

from __future__ import annotations

import os
import subprocess

import typer
import yaml
from rich.table import Table

from brain.cli._factory import console
from brain.config import _load_config_payload_with_sources, get_config_path, get_settings


def build_starter_config() -> dict:
    """Return the starter config payload used by ``sb config init``."""
    return {
        "imports": [
            "config.d/paths.yaml",
            "config.d/models.yaml",
            "config.d/apple.yaml",
            "config.d/indriya.yaml",
        ],
        "paths": {
            "vault": str(get_settings().paths.vault),
        },
        "retrieval": {
            "top_k": 5,
            "embedding_model": "BAAI/bge-small-en-v1.5",
        },
        "context": {
            "max_tokens": 8000,
            "auto_compact": True,
        },
        "time": {
            "timezone_source": "system",
            "timezone": None,
            "apply_local_timezone_to_prompts": True,
            "assume_naive_datetimes_are_local": True,
        },
        "agents": {
            "default_profile": "default",
        },
        "voice": {
            "enabled": False,
            "mode": "push-to-talk",
            "barge_in": True,
            "vad": {"mode": "energy", "silence_stop_ms": 900},
            "streaming_speak": {"enabled": False},
        },
    }


def write_starter_config(config_path, *, overwrite: bool = False) -> bool:
    """Write a starter config file and return True when a file was written."""
    if config_path.exists() and not overwrite:
        return False
    config_path.parent.mkdir(parents=True, exist_ok=True)
    (config_path.parent / "config.d").mkdir(parents=True, exist_ok=True)
    with open(config_path, "w") as f:
        yaml.safe_dump(build_starter_config(), f, default_flow_style=False)
    return True


def register(app: typer.Typer) -> None:
    @app.command("show")
    def config_show():
        """Display all effective configuration values with their source."""
        settings = get_settings()
        config_path = get_config_path()
        has_file = config_path.exists()

        # Load raw file values for source detection
        file_data: dict = {}
        file_origins: dict[str, str] = {}
        if has_file:
            file_data, file_origins = _load_config_payload_with_sources(config_path)

        table = Table(title="SecondBrain Configuration")
        table.add_column("Key", style="cyan")
        table.add_column("Value", style="white")
        table.add_column("Source", style="dim")
        table.add_column("Path", style="dim", overflow="fold")

        def _walk(obj, prefix: str = "", file_section=None):
            if file_section is None:
                file_section = file_data
            for field_name in obj.__class__.model_fields:
                dotted = f"{prefix}{field_name}" if prefix else field_name
                value = getattr(obj, field_name, None)
                child_file = (
                    file_section.get(field_name) if isinstance(file_section, dict) else None
                )
                if hasattr(value.__class__, "model_fields"):
                    _walk(value, dotted + ".", child_file)
                else:
                    # Determine source
                    env_key = f"SB_{dotted.upper().replace('.', '_')}"
                    if os.environ.get(env_key):
                        source = f"env ({env_key})"
                        source_path = ""
                    elif child_file is not None:
                        source = "yaml"
                        source_path = file_origins.get(dotted, str(config_path))
                    else:
                        source = "default"
                        source_path = ""
                    display = str(value)
                    if len(display) > 60:
                        display = display[:57] + "..."
                    table.add_row(dotted, display, source, source_path)

        _walk(settings)
        console.print(table)

    @app.command("set")
    def config_set(
        key: str = typer.Argument(..., help="Dotted config key (e.g. retrieval.top_k)"),
        value: str = typer.Argument(..., help="New value"),
    ):
        """Update a single configuration value in the YAML file."""
        config_path = get_config_path()
        config_path.parent.mkdir(parents=True, exist_ok=True)

        data: dict = {}
        if config_path.exists():
            with open(config_path) as f:
                data = yaml.safe_load(f) or {}

        parts = key.split(".")
        target = data
        for part in parts[:-1]:
            target = target.setdefault(part, {})

        # Try to cast to int/float/bool
        raw = value
        if raw.lower() in ("true", "false"):
            raw = raw.lower() == "true"
        else:
            try:
                raw = int(raw)
            except ValueError:
                try:
                    raw = float(raw)
                except ValueError:
                    pass

        target[parts[-1]] = raw

        with open(config_path, "w") as f:
            yaml.safe_dump(data, f, default_flow_style=False)

        console.print(f"[green]Set[/green] {key} = {raw}  [dim](in {config_path})[/dim]")

    @app.command("edit")
    def config_edit():
        """Open the configuration file in $EDITOR."""
        config_path = get_config_path()
        config_path.parent.mkdir(parents=True, exist_ok=True)
        if not config_path.exists():
            config_path.write_text("# SecondBrain configuration\n", encoding="utf-8")
        editor = os.environ.get("EDITOR", "vi")
        subprocess.call([editor, str(config_path)])

    @app.command("path")
    def config_path():
        """Print the configuration file path."""
        console.print(str(get_config_path()))

    @app.command("init")
    def config_init(
        force: bool = typer.Option(False, "--force", "-f", help="Overwrite existing config"),
    ):
        """Generate a starter config.yaml with documented defaults."""
        config_path = get_config_path()
        if config_path.exists() and not force:
            console.print(f"[yellow]Config already exists:[/yellow] {config_path}")
            console.print("[dim]Use --force to overwrite.[/dim]")
            raise typer.Exit(0)

        write_starter_config(config_path, overwrite=True)
        console.print(f"[green]Config created:[/green] {config_path}")
        console.print("[dim]Next: sb doctor to verify your environment[/dim]")
