"""Operator commands for local agent identity controls."""

from __future__ import annotations

import json
from typing import Any

import typer
from rich.json import JSON
from rich.table import Table

from brain.a2a.agent_card import AgentCardRegistry
from brain.a2a.card_signing import A2AAgentCardSigner
from brain.agent_builder.models import AgentLifecycle, OwnershipSpec
from brain.agent_builder.registry import AgentRegistry
from brain.agent_identity import LocalIdentityKeyStore, agent_subject_for_manifest
from brain.cli._factory import _ensure_initialized, console, get_event_log


def register(agent_identity_app: typer.Typer) -> None:
    @agent_identity_app.command("revoke")
    def revoke_agent_identity(
        agent: str = typer.Argument(..., help="Agent id or slug to revoke."),
        reason: str = typer.Option("operator_revoked", "--reason", help="Revocation reason."),
        actor: str = typer.Option("operator", "--actor", help="Audit actor."),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """Revoke a registered agent identity locally."""

        settings = _ensure_initialized()
        registry = AgentRegistry.from_settings(settings)
        manifest = registry.get_agent(agent)
        if manifest is None:
            _emit_not_found(agent, json_out=json_out)

        assert manifest is not None
        before_lifecycle = _lifecycle_value(manifest.lifecycle)
        ownership = manifest.ownership or OwnershipSpec(owner_id=actor or "operator")
        revoked = manifest.model_copy(
            update={
                "ownership": ownership.model_copy(
                    update={
                        "lifecycle": AgentLifecycle.REVOKED,
                        "created_by": ownership.created_by or actor,
                    }
                )
            }
        )
        registry.update_agent(revoked)
        registry.set_status(revoked.id, "archived")
        AgentCardRegistry(db_path=settings.paths.db_path).delete(revoked.id)

        trace_id = f"agent-identity:revoke:{revoked.id}"
        event_id = get_event_log().log_event(
            event_type="agent_identity.revoked",
            actor=actor,
            inputs={"agent": agent, "reason": reason},
            outputs={
                "agent_id": revoked.id,
                "agent_urn": revoked.agent_urn,
                "before_lifecycle": before_lifecycle,
                "after_lifecycle": _lifecycle_value(revoked.lifecycle),
                "status": "archived",
            },
            status="completed",
            trace_id=trace_id,
            metadata={
                "agent_identity_subject": revoked.agent_urn,
                "agent_identity_event": "revoked",
                "agent_id": revoked.id,
                "reason": reason,
            },
        )
        payload = {
            "ok": True,
            "agent_id": revoked.id,
            "agent_slug": revoked.slug,
            "agent_urn": revoked.agent_urn,
            "lifecycle": _lifecycle_value(revoked.lifecycle),
            "status": "archived",
            "reason": reason,
            "event_id": event_id,
            "trace_id": trace_id,
        }
        _emit(payload, json_out=json_out)

    @agent_identity_app.command("rotate-key")
    def rotate_agent_identity_key(
        include_a2a_card: bool = typer.Option(
            False,
            "--a2a-card/--no-a2a-card",
            help="Also rotate the local A2A agent-card signing key.",
        ),
        actor: str = typer.Option("operator", "--actor", help="Audit actor."),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """Rotate local signing keys used for agent identity claims."""

        settings = _ensure_initialized()
        state_dir = settings.paths.state_dir
        identity_store = LocalIdentityKeyStore(state_dir)
        previous = identity_store.load()
        rotated = identity_store.rotate()

        payload: dict[str, Any] = {
            "ok": True,
            "identity_key": {
                "key_id": rotated.key_id,
                "issuer": rotated.issuer,
                "created_at": rotated.created_at,
                "rotated_from_key_id": rotated.rotated_from_key_id,
                "trusted_previous_key_count": len(identity_store.trusted_materials()),
            },
            "a2a_card_key": None,
        }
        if include_a2a_card:
            signer = A2AAgentCardSigner(state_dir=state_dir)
            payload["a2a_card_key"] = {"key_id": signer.rotate_key()}

        trace_id = "agent-identity:rotate-key"
        event_id = get_event_log().log_event(
            event_type="agent_identity.key_rotated",
            actor=actor,
            inputs={"include_a2a_card": include_a2a_card},
            outputs={
                "key_id": rotated.key_id,
                "rotated_from_key_id": previous.key_id if previous else "",
                "a2a_card_key_id": (payload["a2a_card_key"] or {}).get("key_id", ""),
            },
            status="completed",
            trace_id=trace_id,
            metadata={
                "agent_identity_event": "key_rotated",
                "agent_identity_key_id": rotated.key_id,
                "agent_identity_rotated_from_key_id": previous.key_id if previous else "",
            },
        )
        payload["event_id"] = event_id
        payload["trace_id"] = trace_id
        _emit(payload, json_out=json_out)

    @agent_identity_app.command("trace")
    def trace_agent_identity(
        agent: str = typer.Option(
            "",
            "--agent",
            help="Agent id, slug, or canonical agent URN. Omit to show all identity events.",
        ),
        trace_id: str = typer.Option("", "--trace-id", help="Filter by runtime trace id."),
        session_id: str = typer.Option("", "--session-id", help="Filter by session id."),
        limit: int = typer.Option(25, "--limit", min=1, max=200, help="Maximum rows per source."),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """Show local event/tool-call trace rows carrying agent identity metadata."""

        settings = _ensure_initialized()
        subject = _resolve_agent_subject(settings, agent, json_out=json_out)
        event_log = get_event_log()
        events = [
            row
            for row in event_log.list_events(
                limit=limit,
                trace_id=trace_id or None,
                session_id=session_id or None,
            )
            if _row_matches_identity(row, subject=subject)
        ]
        tool_calls = [
            row
            for row in event_log.list_tool_calls(
                limit=limit,
                trace_id=trace_id or None,
                session_id=session_id or None,
            )
            if _row_matches_identity(row, subject=subject)
        ]
        payload = {
            "agent": agent or None,
            "agent_identity_subject": subject,
            "trace_id": trace_id or None,
            "session_id": session_id or None,
            "events": [_normalize_row(row) for row in events],
            "tool_calls": [_normalize_row(row) for row in tool_calls],
            "counts": {"events": len(events), "tool_calls": len(tool_calls)},
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not events and not tool_calls:
            console.print("[dim]No agent identity trace rows found.[/dim]")
            return
        table = Table(title="Agent Identity Trace")
        table.add_column("Source", style="cyan")
        table.add_column("When", style="dim")
        table.add_column("Type/Tool", style="magenta")
        table.add_column("Status")
        table.add_column("Trace")
        table.add_column("Subject")
        for row in payload["events"]:
            table.add_row(
                "event",
                str(row.get("ts") or ""),
                str(row.get("event_type") or ""),
                str(row.get("status") or ""),
                str(row.get("trace_id") or ""),
                str((row.get("metadata") or {}).get("agent_identity_subject") or ""),
            )
        for row in payload["tool_calls"]:
            table.add_row(
                "tool",
                str(row.get("created_at") or ""),
                str(row.get("tool_name") or ""),
                str(row.get("status") or ""),
                str(row.get("trace_id") or ""),
                str((row.get("metadata") or {}).get("agent_identity_subject") or ""),
            )
        console.print(table)


def _emit(payload: dict[str, Any], *, json_out: bool) -> None:
    if json_out:
        typer.echo(json.dumps(payload, indent=2))
        return
    console.print(JSON(json.dumps(payload, indent=2)))


def _emit_not_found(agent: str, *, json_out: bool) -> None:
    payload = {"ok": False, "error": "agent_not_found", "agent": agent}
    if json_out:
        typer.echo(json.dumps(payload, indent=2))
    else:
        console.print(f"[red]Agent not found:[/red] {agent}")
    raise typer.Exit(1)


def _lifecycle_value(value: Any) -> str:
    return str(getattr(value, "value", value) or "")


def _resolve_agent_subject(settings: Any, agent: str, *, json_out: bool) -> str:
    candidate = agent.strip()
    if not candidate:
        return ""
    if candidate.startswith("agent:"):
        return candidate
    manifest = AgentRegistry.from_settings(settings).get_agent(candidate)
    if manifest is None:
        _emit_not_found(candidate, json_out=json_out)
    assert manifest is not None
    return str(agent_subject_for_manifest(manifest))


def _row_matches_identity(row: dict[str, Any], *, subject: str) -> bool:
    metadata = _metadata(row)
    row_subject = str(metadata.get("agent_identity_subject") or "")
    if subject:
        return row_subject == subject
    return bool(row_subject or str(metadata.get("agent_identity_event") or ""))


def _metadata(row: dict[str, Any]) -> dict[str, Any]:
    raw = row.get("metadata_json")
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return {"_invalid_metadata_json": raw}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _normalize_row(row: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(row)
    normalized["metadata"] = _metadata(row)
    normalized.pop("metadata_json", None)
    for key in (
        "inputs_json",
        "outputs_json",
        "artifacts_json",
        "tool_args_json",
        "tool_result_json",
    ):
        raw = normalized.get(key)
        if isinstance(raw, str) and raw.strip():
            try:
                normalized[key.removesuffix("_json")] = json.loads(raw)
            except json.JSONDecodeError:  # silent-ok: fail-soft, surface via metric/log elsewhere
                normalized[key.removesuffix("_json")] = raw
            normalized.pop(key, None)
    return normalized
