"""``sb onboard`` - guided setup for a working SecondBrain environment."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import typer
import yaml
from rich.table import Table

from brain.cli._factory import _ensure_initialized, console
from brain.cli.config_cmd import write_starter_config
from brain.cli.context import run_context_index
from brain.config import get_config_path, get_settings, reset_settings
from brain.interactive_prompt import prompt_confirm, prompt_text
from brain.policies import approval_mode_for_permission
from brain.policies.approval_mode import parse_approval_mode
from brain.registry.layers import deep_merge_dict, load_yaml_file
from brain.runtime.readiness import (
    collect_cli_readiness,
    default_synthesis_provider_summary,
    ensure_vault_scaffold,
    selectable_synthesis_provider_names,
    selectable_synthesis_provider_statuses,
)

_APPROVAL_TO_PERMISSION = {
    "read_only": "plan",
    "safe": "ask",
    "full": "auto_edit",
}


@dataclass(frozen=True)
class OnboardChoices:
    vault_path: Path
    provider: str | None
    approval_mode: str
    voice_enabled: bool
    build_knowledge: bool
    build_index: bool


@dataclass(frozen=True)
class ConfigWriteResult:
    changed_keys: list[str]
    preserved_keys: list[str]


def _current_provider(settings) -> str | None:
    for name in settings.resilience.providers:
        normalized = str(name or "").strip().lower()
        if normalized:
            return normalized
    return None


def _default_provider(settings) -> str | None:
    current = _current_provider(settings)
    supported = set(selectable_synthesis_provider_names())
    if current in supported:
        return current
    available = [name for name, ready in selectable_synthesis_provider_statuses() if ready]
    if available:
        return available[0]
    if current in supported:
        return current
    return None


def _prompt_choice(prompt: str, choices: list[str], *, default: str) -> str:
    allowed = {item.strip().lower() for item in choices}

    def _validate(value: str) -> str | None:
        if value.strip().lower() not in allowed:
            return f"Choose one of: {', '.join(choices)}."
        return None

    return (
        prompt_text(
            console=console,
            prompt=f"{prompt} [{'/'.join(choices)}]",
            default=default,
            required=True,
            validator=_validate,
            history_name="onboard_choices",
        )
        .strip()
        .lower()
    )


def _load_config_document(config_path: Path) -> dict[str, Any]:
    return load_yaml_file(config_path)


def _write_config_document(config_path: Path, payload: dict[str, Any]) -> None:
    config_path.parent.mkdir(parents=True, exist_ok=True)
    with config_path.open("w", encoding="utf-8") as handle:
        yaml.safe_dump(payload, handle, default_flow_style=False, sort_keys=False)


def _nested_value(payload: dict[str, Any], dotted_key: str) -> Any:
    current: Any = payload
    for part in dotted_key.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _has_nested_key(payload: dict[str, Any], dotted_key: str) -> bool:
    current: Any = payload
    for part in dotted_key.split("."):
        if not isinstance(current, dict) or part not in current:
            return False
        current = current[part]
    return True


def _set_nested_value(payload: dict[str, Any], dotted_key: str, value: Any) -> dict[str, Any]:
    parts = dotted_key.split(".")
    root = dict(payload)
    current = root
    for part in parts[:-1]:
        existing = current.get(part)
        if not isinstance(existing, dict):
            existing = {}
        else:
            existing = dict(existing)
        current[part] = existing
        current = existing
    current[parts[-1]] = value
    return root


def _persist_choices(
    config_path: Path,
    *,
    choices: OnboardChoices,
    overwrite_existing: bool,
) -> ConfigWriteResult:
    existing = _load_config_document(config_path)
    managed_values: dict[str, Any] = {
        "paths.vault": str(choices.vault_path),
        "policies.permission_mode": _APPROVAL_TO_PERMISSION[choices.approval_mode],
        "voice.enabled": choices.voice_enabled,
    }
    if choices.provider:
        managed_values["resilience.providers"] = [choices.provider]

    merged = dict(existing)
    changed_keys: list[str] = []
    preserved_keys: list[str] = []
    for dotted_key, new_value in managed_values.items():
        has_existing = _has_nested_key(existing, dotted_key)
        current_value = _nested_value(existing, dotted_key)
        if has_existing and not overwrite_existing:
            preserved_keys.append(dotted_key)
            continue
        if current_value != new_value:
            changed_keys.append(dotted_key)
        merged = _set_nested_value(merged, dotted_key, new_value)

    if choices.provider and "resilience.providers" not in preserved_keys:
        # `make setup` writes a chat provider and model, and those would win.
        chat_provider = _nested_value(existing, "chat.default_provider")
        if chat_provider and chat_provider != choices.provider:
            merged = _set_nested_value(merged, "chat.default_provider", choices.provider)
            changed_keys.append("chat.default_provider")
            if _nested_value(existing, "chat.default_model"):
                merged = _set_nested_value(merged, "chat.default_model", None)
                changed_keys.append("chat.default_model")

    merged = deep_merge_dict(existing, merged)
    _write_config_document(config_path, merged)
    return ConfigWriteResult(changed_keys=changed_keys, preserved_keys=preserved_keys)


def _sqlite_health(db_path: Path) -> tuple[str, str]:
    if not db_path.exists():
        return "pending", "database will be created on first run"
    try:
        with sqlite3.connect(str(db_path)) as conn:
            journal_mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0] or "")
            integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0] or "")
        if integrity.lower() == "ok":
            detail = journal_mode or "ok"
            return "healthy", f"integrity ok, journal={detail}"
        return "warning", integrity
    except sqlite3.Error as exc:
        return "warning", str(exc)


def _state_db_summary(settings) -> dict[str, Any]:
    db_files = (
        ("runtime", settings.paths.runtime_db_path),
        ("memory", settings.paths.memory_db_path),
        ("knowledge", settings.paths.knowledge_db_path),
        ("work", settings.paths.work_db_path),
        ("travel", settings.paths.travel_db_path),
        ("antahkarana", settings.paths.antahkarana_db_path),
    )
    files: dict[str, dict[str, str]] = {}
    statuses: list[str] = []
    created_count = 0
    for label, db_path in db_files:
        status, detail = _sqlite_health(db_path)
        files[label] = {
            "path": str(db_path),
            "status": status,
            "detail": detail,
        }
        statuses.append(status)
        if db_path.exists():
            created_count += 1

    if any(status == "warning" for status in statuses):
        overall_status = "warning"
    elif created_count == 0:
        overall_status = "pending"
    elif all(status == "healthy" for status in statuses):
        overall_status = "healthy"
    else:
        overall_status = "partial"

    return {
        "path": str(settings.paths.runtime_db_path),
        "status": overall_status,
        "detail": f"{created_count}/{len(db_files)} split state DBs present",
        "files": files,
    }


def _choose_interactively(
    *,
    config_path: Path,
    defaults: OnboardChoices,
    overwrite_existing: bool,
) -> OnboardChoices:
    readiness = collect_cli_readiness()
    settings = get_settings()
    existing = _load_config_document(config_path)
    provider_default = defaults.provider or "skip"
    provider_choices = list(selectable_synthesis_provider_names()) + ["skip"]
    provider_help = ", ".join(
        f"{name} ({'ready' if ready else 'missing key'})"
        for name, ready in selectable_synthesis_provider_statuses()
    )

    console.print("[bold]SecondBrain Onboard[/bold]\n")
    console.print(f"[dim]Config:[/dim] {config_path}")
    console.print(f"[dim]Provider keys:[/dim] {provider_help}")
    if existing and not overwrite_existing:
        console.print(
            "[dim]Existing onboarding-managed settings will be preserved unless missing. "
            "Use --force to overwrite them.[/dim]"
        )

    if existing and _has_nested_key(existing, "paths.vault") and not overwrite_existing:
        vault_value = str(_nested_value(existing, "paths.vault"))
        console.print(f"[dim]Preserving paths.vault = {vault_value}[/dim]")
    else:
        vault_value = prompt_text(
            console=console,
            prompt="Vault path",
            default=str(defaults.vault_path or readiness.vault_path),
            required=True,
            history_name="onboard_vault_path",
        )

    if existing and _has_nested_key(existing, "resilience.providers") and not overwrite_existing:
        providers_value = _nested_value(existing, "resilience.providers") or []
        provider_value = (
            str(providers_value[0]).strip().lower()
            if isinstance(providers_value, list) and providers_value
            else "skip"
        )
        console.print(f"[dim]Preserving resilience.providers = {provider_value}[/dim]")
    else:
        provider_value = _prompt_choice("LLM provider", provider_choices, default=provider_default)

    if (
        existing
        and _has_nested_key(existing, "policies.permission_mode")
        and not overwrite_existing
    ):
        permission_mode = (
            str(_nested_value(existing, "policies.permission_mode") or "").strip().lower()
        )
        approval_mode = approval_mode_for_permission(settings.policies.permission_mode).value
        console.print(
            "[dim]Preserving policies.permission_mode = "
            f"{permission_mode or settings.policies.permission_mode}[/dim]"
        )
    else:
        approval_mode = _prompt_choice(
            "Approval mode",
            ["read_only", "safe", "full"],
            default=defaults.approval_mode
            or approval_mode_for_permission(settings.policies.permission_mode).value,
        )

    if existing and _has_nested_key(existing, "voice.enabled") and not overwrite_existing:
        voice_enabled = bool(_nested_value(existing, "voice.enabled"))
        console.print(f"[dim]Preserving voice.enabled = {voice_enabled}[/dim]")
    else:
        voice_enabled = prompt_confirm(
            console=console,
            prompt="Enable voice mode by default?",
            default=bool(defaults.voice_enabled),
            history_name="onboard_voice",
        )
    build_knowledge = prompt_confirm(
        console=console,
        prompt="Build promoted knowledge now?",
        default=defaults.build_knowledge,
        history_name="onboard_knowledge",
    )
    build_index = prompt_confirm(
        console=console,
        prompt="Build the optional offline context index now?",
        default=defaults.build_index,
        history_name="onboard_index",
    )

    return OnboardChoices(
        vault_path=Path(vault_value).expanduser(),
        provider=None if provider_value == "skip" else provider_value,
        approval_mode=approval_mode,
        voice_enabled=voice_enabled,
        build_knowledge=build_knowledge,
        build_index=build_index,
    )


def _choose_non_interactive(
    *,
    settings,
    vault: str | None,
    provider: str | None,
    approval_mode: str | None,
    voice_enabled: bool | None,
    build_knowledge: bool | None,
    build_index: bool | None,
) -> OnboardChoices:
    readiness = collect_cli_readiness()
    chosen_provider = provider or _default_provider(settings)
    chosen_approval = (
        approval_mode or approval_mode_for_permission(settings.policies.permission_mode).value
    )
    chosen_voice = settings.voice.enabled if voice_enabled is None else voice_enabled
    chosen_vault = Path(vault).expanduser() if vault else settings.paths.vault
    try:
        vault_has_docs = any(chosen_vault.expanduser().rglob("*.md"))
    except Exception:
        vault_has_docs = False
    chosen_build_knowledge = (
        build_knowledge
        if build_knowledge is not None
        else (vault_has_docs and not readiness.promoted_knowledge_ready)
    )
    chosen_build_index = (
        build_index
        if build_index is not None
        else (chosen_build_knowledge or not readiness.context_index_ready)
    )
    return OnboardChoices(
        vault_path=chosen_vault,
        provider=chosen_provider,
        approval_mode=chosen_approval,
        voice_enabled=chosen_voice,
        build_knowledge=chosen_build_knowledge,
        build_index=chosen_build_index,
    )


def _run_onboard_knowledge_build(vault_path: Path) -> dict[str, Any]:
    from brain.cli.ingest import _run_capture_ingest

    summary = _run_capture_ingest(
        vault_path,
        recursive=True,
        force=False,
        project=None,
        tags=[],
        meeting=False,
        defer=False,
    )
    return {
        "status": "ok",
        "files": int(summary.indexed_count),
        "chunks": int(summary.total_chunks),
        "routing": dict(summary.routing_counts),
    }


def _summary_payload(
    *,
    choices: OnboardChoices,
    config_path: Path,
    created_config: bool,
    created_paths: list[Path],
    config_write: ConfigWriteResult,
    knowledge_result: dict[str, Any] | None,
    index_result: dict[str, Any] | None,
) -> dict[str, Any]:
    readiness = collect_cli_readiness()
    settings = get_settings()
    provider_name, provider_status, provider_detail = default_synthesis_provider_summary(settings)
    final_provider = provider_name or choices.provider or _default_provider(settings)
    final_vault_path = settings.paths.vault
    final_permission_mode = str(settings.policies.permission_mode)
    final_approval_mode = approval_mode_for_permission(settings.policies.permission_mode).value
    final_voice_enabled = bool(settings.voice.enabled)
    db_summary = _state_db_summary(settings)
    knowledge_status = "ready" if readiness.promoted_knowledge_ready else "pending"
    knowledge_detail = (
        f"{readiness.promoted_knowledge_count} promoted records"
        if readiness.promoted_knowledge_ready
        else "not built"
    )
    if knowledge_result is not None:
        knowledge_status = str(knowledge_result.get("status", "ok"))
        knowledge_detail = (
            f"{int(knowledge_result.get('files', 0))} files, "
            f"{int(knowledge_result.get('chunks', 0))} chunks"
        )
    context_status = "ready" if readiness.context_index_ready else "pending"
    context_detail = (
        f"{readiness.context_item_count} items" if readiness.context_index_ready else "not built"
    )
    if index_result is not None:
        context_status = str(index_result.get("status", "ok"))
        context_detail = f"{int(index_result.get('count', 0))} items"

    return {
        "config": {
            "path": str(config_path),
            "created": created_config,
            "changed_keys": list(config_write.changed_keys),
            "preserved_keys": list(config_write.preserved_keys),
        },
        "workspace": {
            "vault_path": str(final_vault_path),
            "created_paths": [str(path) for path in created_paths],
            "doc_count": readiness.vault_doc_count,
        },
        "provider": {
            "selected": final_provider,
            "status": provider_status,
            "detail": provider_detail,
        },
        "promoted_knowledge": {
            "status": knowledge_status,
            "detail": knowledge_detail,
            "built_now": knowledge_result is not None,
        },
        "context_index": {
            "status": context_status,
            "detail": context_detail,
            "built_now": index_result is not None,
        },
        "database": {
            "path": str(db_summary["path"]),
            "status": str(db_summary["status"]),
            "detail": str(db_summary["detail"]),
            "files": dict(db_summary["files"]),
        },
        "approval_mode": final_approval_mode,
        "permission_mode": final_permission_mode,
        "voice_enabled": final_voice_enabled,
        "next_commands": _next_commands(
            readiness,
            knowledge_result_built=knowledge_result is not None,
            index_result_built=index_result is not None,
        ),
    }


def _render_summary(summary: dict[str, Any]) -> None:
    table = Table(title="Environment Summary")
    table.add_column("Component", style="cyan")
    table.add_column("Status", style="white")
    table.add_column("Detail", style="dim")

    config = summary["config"]
    table.add_row(
        "Config",
        "created" if config["created"] else "ready",
        str(config["path"]),
    )
    if config["changed_keys"]:
        table.add_row("Config changes", "updated", ", ".join(config["changed_keys"]))
    if config["preserved_keys"]:
        table.add_row("Config preserved", "kept", ", ".join(config["preserved_keys"]))

    workspace = summary["workspace"]
    workspace_status = "ready"
    if workspace["created_paths"]:
        workspace_status = "scaffolded"
    table.add_row(
        "Workspace",
        workspace_status,
        f"{workspace['vault_path']} ({workspace['doc_count']} docs)",
    )

    provider = summary["provider"]
    table.add_row("Provider", str(provider["status"]), str(provider["detail"]))

    knowledge = summary["promoted_knowledge"]
    table.add_row("Promoted knowledge", str(knowledge["status"]), str(knowledge["detail"]))

    context = summary["context_index"]
    table.add_row("Offline context index", str(context["status"]), str(context["detail"]))

    database = summary["database"]
    table.add_row("State DBs", str(database["status"]), str(database["detail"]))
    table.add_row(
        "Approval mode",
        str(summary["approval_mode"]),
        f"permission={summary['permission_mode']}",
    )
    table.add_row(
        "Voice",
        "enabled" if summary["voice_enabled"] else "disabled",
        "default interactive voice setting",
    )

    console.print()
    console.print(table)
    console.print("\n[bold]Next commands[/bold]")
    for command in summary["next_commands"]:
        console.print(f"  [cyan]{command}[/cyan]")


def _next_commands(
    readiness, *, knowledge_result_built: bool, index_result_built: bool
) -> list[str]:
    commands = [
        "sb home",
        "sb today",
        'sb capture note "Remember this"',
        "sb inbox brief",
    ]
    if readiness.vault_doc_count == 0:
        commands[2] = "sb ingest vault/"
    if not readiness.promoted_knowledge_ready and not knowledge_result_built:
        commands[2] = "sb ingest vault/"
    elif not readiness.context_index_ready and not index_result_built:
        commands[2] = "sb context index"
    # Keep ordering stable while avoiding duplicate commands when setup is partial.
    return list(dict.fromkeys(commands))[:4]


def register(app: typer.Typer) -> None:
    @app.command()
    def onboard(
        yes: bool = typer.Option(
            False,
            "--yes",
            help="Accept safe defaults without prompting.",
        ),
        vault: str | None = typer.Option(
            None,
            "--vault",
            help="Vault path to persist into config.",
        ),
        provider: str | None = typer.Option(
            None,
            "--provider",
            help="Preferred provider: openai, anthropic, gemini, or qwen.",
        ),
        approval_mode: str | None = typer.Option(
            None,
            "--approval-mode",
            help="Approval mode: read_only, safe, or full.",
        ),
        force: bool = typer.Option(
            False,
            "--force",
            help="Overwrite onboarding-managed config keys even when they already exist.",
        ),
        voice_enabled: bool | None = typer.Option(
            None,
            "--enable-voice/--disable-voice",
            help="Persist the default voice mode.",
        ),
        build_knowledge: bool | None = typer.Option(
            None,
            "--build-knowledge/--skip-knowledge",
            help="Build promoted knowledge during onboarding.",
        ),
        build_index: bool | None = typer.Option(
            None,
            "--build-index/--skip-index",
            help="Build the optional offline context index during onboarding.",
        ),
        json_out: bool = typer.Option(
            False,
            "--json",
            help="Emit a machine-readable onboarding summary.",
        ),
    ) -> None:
        """Guided setup for config, workspace scaffolding, promoted knowledge, and first-run readiness."""  # noqa: E501
        settings = get_settings()
        config_file = get_config_path()

        if provider is not None:
            normalized_provider = provider.strip().lower()
            if normalized_provider not in selectable_synthesis_provider_names():
                allowed = ", ".join(selectable_synthesis_provider_names())
                raise typer.BadParameter(f"provider must be one of: {allowed}")
            provider = normalized_provider
        if approval_mode is not None:
            try:
                approval_mode = parse_approval_mode(approval_mode).value
            except ValueError as exc:  # pragma: no cover - Typer formatting path
                raise typer.BadParameter(str(exc)) from exc

        choices = _choose_non_interactive(
            settings=settings,
            vault=vault,
            provider=provider,
            approval_mode=approval_mode,
            voice_enabled=voice_enabled,
            build_knowledge=build_knowledge,
            build_index=build_index,
        )
        if not yes:
            choices = _choose_interactively(
                config_path=config_file,
                defaults=choices,
                overwrite_existing=force,
            )

        created_config = False
        if not config_file.exists():
            created_config = write_starter_config(config_file, overwrite=False)

        created_paths = ensure_vault_scaffold(choices.vault_path)
        config_write = _persist_choices(
            config_file,
            choices=choices,
            overwrite_existing=force,
        )
        reset_settings()
        settings = _ensure_initialized()

        knowledge_result: dict[str, Any] | None = None
        if choices.build_knowledge:
            try:
                knowledge_result = _run_onboard_knowledge_build(choices.vault_path)
            except Exception as exc:  # noqa: BLE001
                knowledge_result = {"status": "error", "files": 0, "chunks": 0, "error": str(exc)}

        index_result: dict[str, Any] | None = None
        if choices.build_index:
            try:
                index_result = run_context_index(json_out=False)
            except Exception as exc:  # noqa: BLE001
                index_result = {"status": "error", "count": 0, "error": str(exc)}

        summary = _summary_payload(
            choices=choices,
            config_path=config_file,
            created_config=created_config,
            created_paths=created_paths,
            config_write=config_write,
            knowledge_result=knowledge_result,
            index_result=index_result,
        )

        if json_out:
            typer.echo(json.dumps(summary, indent=2))
            return

        _render_summary(summary)
