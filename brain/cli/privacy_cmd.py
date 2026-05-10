"""Privacy and trust audit commands."""

from __future__ import annotations

import json
from typing import Any

import typer
from rich.table import Table

from brain.cli._factory import console
from brain.trust import build_permission_explanation, build_privacy_audit


def register(root_app: typer.Typer, privacy_app: typer.Typer) -> None:
    @privacy_app.command("audit")
    def privacy_audit(
        permission_mode: str | None = typer.Option(
            None,
            "--permission-mode",
            help="Override effective permission mode: ask|plan|auto_edit|bypass.",
        ),
        approval_mode: str | None = typer.Option(
            None,
            "--approval-mode",
            help="Approval mode alias: read_only|safe|full.",
        ),
        stale_approval_hours: float = typer.Option(
            24.0,
            "--stale-approval-hours",
            min=0.0,
            help="Age threshold for stale pending approval requests.",
        ),
        fail_on_warn: bool = typer.Option(
            False,
            "--fail-on-warn",
            help="Exit non-zero when warnings or risks are present.",
        ),
        fail_on_risk: bool = typer.Option(
            False,
            "--fail-on-risk",
            help="Exit non-zero when risk findings are present.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
    ) -> None:
        """Audit privacy posture, credentials, connectors, approvals, and permissions."""
        try:
            payload = build_privacy_audit(
                requested_permission_mode=permission_mode,
                requested_approval_mode=approval_mode,
                stale_approval_hours=stale_approval_hours,
            )
        except ValueError as exc:
            console.print(f"[red]Invalid execution mode:[/red] {exc}")
            raise typer.Exit(1) from exc

        if json_out:
            typer.echo(json.dumps(payload, ensure_ascii=True, sort_keys=True))
        else:
            _render_privacy_audit(payload)

        finding_counts = payload.get("summary", {}).get("finding_counts", {})
        risk_count = int(finding_counts.get("risk", 0) or 0)
        warn_count = int(finding_counts.get("warn", 0) or 0)
        if fail_on_risk and risk_count:
            raise typer.Exit(1)
        if fail_on_warn and (risk_count or warn_count):
            raise typer.Exit(1)

    @root_app.command("explain-permissions")
    def explain_permissions(
        permission_mode: str | None = typer.Option(
            None,
            "--permission-mode",
            help="Override effective permission mode: ask|plan|auto_edit|bypass.",
        ),
        approval_mode: str | None = typer.Option(
            None,
            "--approval-mode",
            help="Approval mode alias: read_only|safe|full.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
    ) -> None:
        """Explain effective permission modes, trust boundaries, and approval gates."""
        try:
            payload = build_permission_explanation(
                requested_permission_mode=permission_mode,
                requested_approval_mode=approval_mode,
            )
        except ValueError as exc:
            console.print(f"[red]Invalid execution mode:[/red] {exc}")
            raise typer.Exit(1) from exc

        if json_out:
            typer.echo(json.dumps(payload, ensure_ascii=True, sort_keys=True))
            return
        _render_permission_explanation(payload)


def _render_privacy_audit(payload: dict[str, Any]) -> None:
    summary = payload["summary"]
    paths = payload["paths"]
    permissions = payload["permissions"]
    secrets = payload["secrets"]
    network = payload["network"]
    approvals = payload["approvals"]
    actions = payload["governed_actions"]

    console.print("[bold]Privacy Audit[/bold]")
    console.print(
        f"  Posture: {_color_posture(payload['posture'])} | "
        f"permission={permissions['permission_mode']} approval={permissions['approval_mode']}"
    )
    console.print(
        f"  Pending approvals: {approvals['request_counts']['pending']} "
        f"(stale={approvals['request_counts']['pending_stale']}) | "
        f"governed actions pending={actions['pending_approval_count']}"
    )

    path_table = Table(title="Local Data Roots", show_lines=False)
    path_table.add_column("Surface", style="cyan")
    path_table.add_column("Path")
    path_table.add_column("Exists")
    path_table.add_row("config", paths["config_path"], str(paths["config_exists"]))
    path_table.add_row("state", paths["state_dir"], str(paths["state_dir_exists"]))
    path_table.add_row("vault", paths["vault"], str(paths["vault_exists"]))
    path_table.add_row("prompts", paths["prompts_dir"], "")
    path_table.add_row("wiki", paths["wiki_dir"], "")
    console.print(path_table)

    secret_counts = secrets["source_counts"]
    console.print(
        "[bold]Secrets:[/bold] "
        f"keychain={secret_counts.get('keychain', 0)} "
        f"env={secret_counts.get('env', 0)} "
        f"missing={secret_counts.get('missing', 0)}"
    )
    console.print(
        "[bold]Network:[/bold] "
        f"web_fetch={network['web_fetch']['enabled']} "
        f"connectors={summary['external_connectors_enabled']} "
        f"mcp={network['enabled_mcp_server_count']} "
        f"shell_exec={network['shell_exec']['enabled']}"
    )
    console.print("[bold]Allowed file roots:[/bold] " + ", ".join(paths["allowed_file_roots"]))

    findings = payload["findings"]
    if findings:
        table = Table(title="Findings", show_lines=False)
        table.add_column("Severity", style="bold")
        table.add_column("Code", style="cyan")
        table.add_column("Message")
        for finding in findings:
            table.add_row(
                _color_severity(finding["severity"]),
                finding["code"],
                finding["message"],
            )
        console.print(table)
    else:
        console.print("[green]No findings.[/green]")

    console.print("[bold]Recommendations[/bold]")
    for item in payload["recommendations"]:
        console.print(f"  - {item}")


def _render_permission_explanation(payload: dict[str, Any]) -> None:
    effective = payload["effective"]
    console.print("[bold]Permission Explanation[/bold]")
    console.print(
        f"  Effective mode: permission={effective['permission_mode']} "
        f"approval={effective['approval_mode']} source={effective['mode_source']}"
    )

    modes = Table(title="Mode Aliases", show_lines=False)
    modes.add_column("Approval Mode", style="cyan")
    modes.add_column("Permission Mode", style="magenta")
    modes.add_column("Meaning")
    for row in payload["mode_aliases"]:
        modes.add_row(row["approval_mode"], row["permission_mode"], row["summary"])
    console.print(modes)

    classes = Table(title="Action Classes", show_lines=False)
    classes.add_column("Class", style="cyan")
    classes.add_column("Effective Default", style="yellow")
    classes.add_column("Description")
    for row in payload["action_classes"]:
        classes.add_row(row["class"], row["effective_default"], row["description"])
    console.print(classes)

    console.print("[bold]Approval Flow[/bold]")
    for item in payload["approval_flow"]:
        console.print(f"  - {item}")

    console.print("[bold]Inspect[/bold]")
    for name, command in payload["inspection_commands"].items():
        console.print(f"  {name}: [cyan]{command}[/cyan]")


def _color_posture(value: str) -> str:
    if value == "attention_required":
        return "[red]attention_required[/red]"
    if value == "guarded_with_warnings":
        return "[yellow]guarded_with_warnings[/yellow]"
    return "[green]guarded[/green]"


def _color_severity(value: str) -> str:
    if value == "risk":
        return "[red]risk[/red]"
    if value == "warn":
        return "[yellow]warn[/yellow]"
    return "[blue]info[/blue]"
